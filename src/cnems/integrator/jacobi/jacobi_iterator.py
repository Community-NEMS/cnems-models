"""
Created as part of the C-NEMS Project.

Written by:  J. F. Hyink
Contact:  jeff@westernspark.us
Created on:  8/7/26

Jacobi iteration over the models selected in the run config, run in parallel

"""

import logging
from collections.abc import Sequence
from contextlib import ExitStack
from pathlib import Path
from typing import Any

from rich.console import Console

from cnems.common.common_config import CommonConfig, ModelConfig
from cnems.common.log_setup import setup_control_loop_logging
from cnems.common.model_sequencer import IterationResult, IterationStatus
from cnems.common.models_modes import ModelType, resolve_models_to_run
from cnems.common.update_package import UpdatePackage, route_updates
from cnems.integrator.bookeeping_utilities import (
    accept_packages,
    final_status,
    log_progress,
    show_iteration,
)
from cnems.integrator.config_sections import check_model_configs
from cnems.integrator.convergence import ConvergenceTracker
from cnems.integrator.iteration_monitor import IterationMonitor
from cnems.integrator.iterative_sequencer import IterativeSequencer, RunStatus
from cnems.integrator.jacobi.jacobi_config import (
    DEFAULT_JACOBI_CONFIG_PATH,
    JacobiConfig,
)
from cnems.integrator.model_worker import ModelWorker, build_step, postprocess_step, update_step
from cnems.models.registry import REGISTRY, build_model_configs

logger = logging.getLogger(__name__)

# the order the models of a run are circuited in, which fixes the order packages are routed (and
# so applied) in and keeps results deterministic:  every model, alphabetical by enum key.  A run
# circuits only its selected models, in this order; JacobiIterator.run can override it
DEFAULT_CIRCUIT: tuple[ModelType, ...] = tuple(
    sorted((model for model in ModelType if model is not ModelType.ALL), key=lambda m: m.name)
)


class JacobiIterator(IterativeSequencer[JacobiConfig]):
    """Jacobi iteration over the models selected by ``models_to_run``.

    Every model solves each iteration, in parallel, on the packages the others sent at the end of
    the previous iteration.  Settings come from ``jacobi_config.toml`` beside this module.
    """

    @property
    def label(self) -> str:
        """Display name."""
        return 'Jacobi'

    @property
    def _config_class(self) -> type[JacobiConfig]:
        """Validates ``jacobi_config.toml``."""
        return JacobiConfig

    @property
    def _default_config_path(self) -> Path:
        """``jacobi_config.toml`` beside this module."""
        return DEFAULT_JACOBI_CONFIG_PATH

    def _process_configs(
        self, common_config: CommonConfig, remainder: dict[str, Any]
    ) -> dict[ModelType, ModelConfig]:
        """Build the config of each model selected by ``common_config.models_to_run``.

        ``ModelType.ALL`` expands as in :func:`resolve_models_to_run`.  Region filters are checked
        where data crosses between models:  each writer requires its model's regions to be closed
        under the crosswalk, and each reader requires the received regions to equal its own.

        Parameters
        ----------
        common_config : CommonConfig
            Common run configuration; its ``models_to_run`` selects the models.
        remainder : dict
            The config file's other sections:  ``elec_config``, ``natural_gas``, and optionally
            ``magic_config``.

        Returns
        -------
        dict of ModelType to ModelConfig
            One config per selected model, in ``models_to_run`` order.

        Raises
        ------
        ValueError
            If a selected model has no config section (other than MAGIC's optional one) or no
            Jacobi support, or the configs cannot run together (``check_model_configs``).
        """
        configs = build_model_configs(resolve_models_to_run(common_config.models_to_run), remainder)
        check_model_configs(configs)
        return configs

    def run(
        self,
        common_config: CommonConfig,
        remainder: dict[str, Any],
        circuit: Sequence[ModelType] = DEFAULT_CIRCUIT,
        **kwargs,
    ) -> tuple[RunStatus, dict[int, list[IterationResult]]]:
        """Run the selected models in parallel until converged or iteration-capped.

        The run stops once every model with an objective has changed by less than
        ``config.epsilon`` (relative to its previous objective) for
        ``config.convergence_iterations`` consecutive iterations, or at ``config.iteration_limit``;
        see :class:`ConvergenceTracker`.  A model in a status outside ``ALLOW_TERMINATION``
        (e.g. ``PENALTY``) keeps the run going.  Each model runs in its own worker process for
        the whole run (:class:`ModelWorker`), which holds its sequencer:  the model is built once,
        then each iteration applies the packages routed to it with ``update_model`` and
        re-solves.  At the end, every model whose last solve did not fail writes its results with
        ``full_postprocess``, converged or not.  The monitor delta mode also comes from
        :attr:`config`.

        Parameters
        ----------
        common_config : CommonConfig
            Common run configuration; its scenario output folder is claimed here, and its
            ``models_to_run`` selects the models.
        remainder : dict
            The config file's other sections:  ``elec_config``, ``natural_gas``, and optionally
            ``magic_config``.
        circuit : sequence of ModelType, default DEFAULT_CIRCUIT
            The order to circuit the selected models in; packages are routed in this order.  It
            must name every selected model, and may name others.
        **kwargs
            Unused; accepted to match :meth:`IterativeSequencer.run`.

        Returns
        -------
        tuple of (RunStatus, dict of int to list of IterationResult)
            ``CONVERGED`` or ``ITERATION_LIMIT``, and each iteration's model results, keyed by
            iteration number.

        Raises
        ------
        ValueError
            If ``circuit`` omits a selected model, or from :meth:`_process_configs`.
        TypeError
            If a model's config is not the class its sequencer expects.
        """
        # claim a fresh scenario output dir, as a standalone run does; the workers get the claimed
        # folder with their pickled copy of the config.  The control process logs to MAIN.log, and
        # each model's worker to a per-model log beside it
        common_config.make_scenario_dir()
        setup_control_loop_logging(common_config.output_folder / 'MAIN.log')
        logger.info('Starting run for scenario "%s"', common_config.scenario_name)

        configs = self._process_configs(common_config, remainder)
        unplaced = set(configs) - set(circuit)
        if unplaced:
            raise ValueError(
                f'circuit {[m.value for m in circuit]} omits selected model(s) '
                f'{sorted(m.value for m in unplaced)}'
            )
        # the run's circuit:  the selected models, in circuit order
        run_circuit = tuple(model for model in circuit if model in configs)
        logger.info('Circuit: %s', [model.value for model in run_circuit])
        # checked here, before any worker starts, as the configs travel as the ModelConfig base
        # which is serializable.
        for model in run_circuit:
            config_class = REGISTRY[model].config_class
            if not isinstance(configs[model], config_class):
                raise TypeError(
                    f'{model} needs a {config_class.__name__}, got {type(configs[model]).__name__}'
                )

        # the exchanges the selected models can carry, and the crosswalks for them, built once and
        # handed to each model's worker as it starts
        exchange = self._build_exchange(run_circuit)

        # set up iterative solve
        iteration = 1
        iteration_limit = self.config.iteration_limit
        tracker = ConvergenceTracker(self.config.epsilon, self.config.convergence_iterations)
        converged = False
        routed_updates = route_updates({}, run_circuit)
        # the last accepted outbound packages per sender, resent while that sender's solves fail
        accepted: dict[ModelType, list[UpdatePackage]] = {}

        # every result from the run, keyed by iteration, for the objective plot
        all_results: dict[int, list[IterationResult]] = {}
        # the text monitor of objective deltas and package traffic, one block per iteration
        monitor = IterationMonitor(run_circuit, delta_mode=self.config.monitor_delta_mode)
        console = Console()

        # one worker process per model for the whole run, each holding its model's sequencer
        with ExitStack() as stack:
            workers = {
                model: stack.enter_context(
                    ModelWorker(
                        model,
                        REGISTRY[model].sequencer_class,
                        exchange,
                        common_config.output_folder / f'{model.value}.log',
                    )
                )
                for model in run_circuit
            }
            # each model is built once, all in parallel; every iteration after updates it in place
            build_futures = {
                model: workers[model].submit(build_step, common_config, configs[model])
                for model in run_circuit
            }
            try:
                build_seconds = {model: build_futures[model].result() for model in run_circuit}
            except Exception:
                logger.exception('A model worker raised during the build; stopping the run')
                raise
            while not converged and iteration <= iteration_limit:
                # submit every model's step before gathering any, so the models solve in parallel
                futures = {
                    model: workers[model].submit(update_step, routed_updates[model])
                    for model in run_circuit
                }
                try:
                    # gathered in circuit order, which fixes the order packages are routed in
                    results: list[IterationResult] = [
                        futures[model].result() for model in run_circuit
                    ]
                except Exception:
                    # record the failure in MAIN.log before it unwinds the run
                    logger.exception(
                        'Iteration %d: a model worker raised; stopping the run', iteration
                    )
                    raise
                if iteration == 1:
                    for result in results:
                        result.timings['build'] = build_seconds[result.model_type]
                all_results[iteration] = results
                # log status of the model's solves, and show this iteration's objective deltas
                # and package traffic
                show_iteration(iteration, results, monitor, console, logger)
                # refresh each sender's accepted packages from this iteration
                for result in results:
                    accept_packages(result, accepted, iteration, logger)
                # TODO:  check the packages produced against exchange.expected, once it is decided
                #        how a missing or unexpected exchange feeds routing and the run status
                routed_updates = route_updates(accepted, run_circuit)

                converged = tracker.update(results)
                log_progress(tracker, iteration, self.config.epsilon, iteration_limit, logger)
                iteration += 1

            last_results = all_results.get(iteration - 1, [])
            status = final_status(converged, iteration - 1, iteration_limit, last_results, logger)

            # the workers still hold the last solved models, so their results can be written
            post_futures = {}
            for result in last_results:
                if result.status is IterationStatus.ERROR:
                    logger.error(
                        '%s: last solve failed, no results written', result.model_type.value
                    )
                    continue
                post_futures[result.model_type] = workers[result.model_type].submit(
                    postprocess_step
                )
            try:
                for future in post_futures.values():
                    future.result()
            except Exception:
                logger.exception('A model worker raised writing results; stopping the run')
                raise
        return status, all_results
