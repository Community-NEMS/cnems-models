"""
Created as part of the C-NEMS Project.

Written by:  Sauleh Siddiqui
Contact:  sauleh@american.edu
Created on:  10/2/26

Gauss-Seidel iteration over the models selected in the run config, solved in turn.

The selected models are built once and held in the control process.  Each iteration runs them in
a fixed order (by default Magic HSM and electricity on the latest gas prices, then gas on that
iteration's capacity and burn), applying each model's inbound packages to its held instance with
``update_model``.  Package routing (``route_updates``), the stopping test and the rest of the
bookkeeping (``src/cnems/integrator/bookeeping_utilities.py``) are shared with the Jacobi iterator.
"""

import logging
from collections.abc import Iterable, Sequence
from pathlib import Path
from time import perf_counter
from typing import Any

from rich.console import Console

from cnems.common.common_config import CommonConfig, ModelConfig
from cnems.common.log_setup import _scenario_log, setup_control_loop_logging
from cnems.common.model_sequencer import (
    IterationResult,
    IterationStatus,
    ModelSequencer,
)
from cnems.common.models_modes import ModelType, resolve_models_to_run
from cnems.common.update_package import (
    HSM_CAPACITY_VALUE,
    NG_ELEC_DEMAND_VALUE,
    NG_HUB_PRICE_VALUE,
    NG_PRICE_VALUE,
    HSMSupplyCapacityPackage,
    NGElectricalDemandPackage,
    NGHubPricePackage,
    NGPricePackage,
    UpdatePackage,
    route_updates,
)
from cnems.integrator.bookeeping_utilities import (
    accept_packages,
    final_status,
    log_progress,
    show_iteration,
)
from cnems.integrator.config_sections import check_model_configs
from cnems.integrator.convergence import ConvergenceTracker
from cnems.integrator.gauss_seidel.gs_config import (
    DEFAULT_GS_CONFIG_PATH,
    GaussSeidelConfig,
)
from cnems.integrator.iteration_monitor import IterationMonitor
from cnems.integrator.iterative_sequencer import IterativeSequencer, RunStatus
from cnems.models.registry import REGISTRY, build_model_configs

logger = logging.getLogger(__name__)

# the order a run's selected models are circuited (solved) in each iteration:  gas sees that
# iteration's capacity and burn.  GaussSeidelIterator.run can override it
GS_CIRCUIT: tuple[ModelType, ...] = (
    ModelType.MAGIC_HSM,
    ModelType.ELECTRICITY,
    ModelType.NATURAL_GAS,
)


def exchange_summary(packages: Iterable[UpdatePackage]) -> dict[str, dict[int, float]]:
    """Total burn and mean gas price by year, from the packages the models exchanged.

    The iteration monitor shows how many entries each package carries; this gives the values.

    Parameters
    ----------
    packages : iterable of UpdatePackage
        Packages sent in one iteration.

    Returns
    -------
    dict
        ``burn_tbtu``, the electricity burn summed over gas regions in TBtu; ``mean_price``, the
        gas price averaged over electricity regions without weights; ``capacity_bcf``, Magic
        HSM's capacity summed over gas regions; and ``hub_price``, the Henry Hub region's gas price;
        each keyed by year.  A package type that was not sent is absent.
    """
    summary: dict[str, dict[int, float]] = {}
    for package in packages:
        if isinstance(package, NGElectricalDemandPackage):
            burn = package.elements[NG_ELEC_DEMAND_VALUE].groupby(level='year').sum() / 1e6
            summary['burn_tbtu'] = dict(
                zip(map(int, burn.index.to_list()), burn.to_list(), strict=True)
            )
        elif isinstance(package, NGPricePackage):
            price = package.elements[NG_PRICE_VALUE].groupby(level='year').mean()
            summary['mean_price'] = dict(
                zip(map(int, price.index.to_list()), price.to_list(), strict=True)
            )
        elif isinstance(package, HSMSupplyCapacityPackage):
            capacity = package.elements[HSM_CAPACITY_VALUE].groupby(level='year').sum()
            summary['capacity_bcf'] = dict(
                zip(map(int, capacity.index.to_list()), capacity.to_list(), strict=True)
            )
        elif isinstance(package, NGHubPricePackage):
            hub = package.elements[NG_HUB_PRICE_VALUE]
            summary['hub_price'] = dict(
                zip(map(int, hub.index.to_list()), hub.to_list(), strict=True)
            )
    return summary


def format_exchange(summary: dict[str, dict[int, float]]) -> str:
    """Render :func:`exchange_summary` as one line for the console and the log.

    Parameters
    ----------
    summary : dict
        From :func:`exchange_summary`.

    Returns
    -------
    str
        The burn and mean gas price by year, or a note that nothing was exchanged.
    """
    parts = []
    if 'burn_tbtu' in summary:
        burn = summary['burn_tbtu']
        parts.append('burn ' + ', '.join(f'{v:,.1f} TBtu ({y})' for y, v in burn.items()))
    if 'mean_price' in summary:
        price = summary['mean_price']
        parts.append(
            'mean gas price ' + ', '.join(f'{v:.3f} USD/MMBtu ({y})' for y, v in price.items())
        )
    if 'capacity_bcf' in summary:
        capacity = summary['capacity_bcf']
        parts.append(
            'Magic HSM capacity ' + ', '.join(f'{v:,.0f} Bcf ({y})' for y, v in capacity.items())
        )
    if 'hub_price' in summary:
        hub = summary['hub_price']
        parts.append('hub price ' + ', '.join(f'{v:.3f} USD/MMBtu ({y})' for y, v in hub.items()))
    return 'Exchanged:  ' + ('; '.join(parts) if parts else 'nothing')


class GaussSeidelIterator(IterativeSequencer[GaussSeidelConfig]):
    """Gauss-Seidel iteration over the models selected by ``models_to_run``.

    Settings come from ``gs_config.toml`` beside this module.  The stopping rule is the Jacobi
    iterator's, so the two can be compared at the same tolerance.
    """

    @property
    def label(self) -> str:
        """Display name."""
        return 'Gauss-Seidel'

    @property
    def _config_class(self) -> type[GaussSeidelConfig]:
        """Validates ``gs_config.toml``."""
        return GaussSeidelConfig

    @property
    def _default_config_path(self) -> Path:
        """``gs_config.toml`` beside this module."""
        return DEFAULT_GS_CONFIG_PATH

    def _process_configs(
        self, common_config: CommonConfig, remainder: dict[str, Any]
    ) -> dict[ModelType, ModelConfig]:
        """Build the config of each model selected by ``common_config.models_to_run``.

        Parameters
        ----------
        common_config : CommonConfig
            Common run configuration; its ``models_to_run`` selects the models
            (``['all']`` selects electricity and natural gas; ``['all', 'magic_hsm']`` adds
            Magic HSM).
        remainder : dict
            The config file's other sections:  one per selected model (``magic_hsm``,
            ``elec_config``, ``natural_gas``).

        Returns
        -------
        dict of ModelType to ModelConfig
            One config per selected model, in ``models_to_run`` order.

        Raises
        ------
        ValueError
            If fewer than two models are selected, a section is missing, or the configs cannot
            run together (``check_model_configs``).
        """
        selected = resolve_models_to_run(common_config.models_to_run)
        if len(set(selected)) < 2:
            raise ValueError(
                'The Gauss-Seidel iterator needs at least two models; '
                f'models_to_run selects {[m.value for m in selected]}'
            )
        configs = build_model_configs(selected, remainder)
        check_model_configs(configs)
        return configs

    def run(
        self,
        common_config: CommonConfig,
        remainder: dict[str, Any],
        circuit: Sequence[ModelType] = GS_CIRCUIT,
        **kwargs,
    ) -> tuple[RunStatus, dict[int, list[IterationResult]]]:
        """Build the selected models once, then iterate until converged or iteration-capped.

        Each iteration runs the models in ``circuit`` order, each on the packages last accepted from
        the others, so a later model sees what an earlier one sent in the same iteration.  A
        model whose status is outside ``ALLOW_OUTBOUND_UPDATES`` keeps its last accepted
        packages, and the run stops as the Jacobi iterator's does (:class:`ConvergenceTracker`).
        The exchanges and region crosswalks are built once, before the models (see
        :meth:`ExchangeSpec.build`); the writers and readers check the crosswalked data against
        each model's regions.  At the end, result files are written for each model whose last
        solve did not fail.

        Parameters
        ----------
        common_config : CommonConfig
            Common run configuration; its scenario output folder is claimed here.
        remainder : dict
            The config file's other sections:  one per selected model.
        circuit : sequence of ModelType, default GS_CIRCUIT
            The order to circuit (solve) the selected models in.  It must name every
            selected model, and may name others.
        **kwargs
            Unused; accepted to match :meth:`IterativeSequencer.run`.

        Returns
        -------
        tuple of (RunStatus, dict of int to list of IterationResult)
            ``CONVERGED`` or ``ITERATION_LIMIT``, and each iteration's results in circuit order.
            Each result's ``timings`` holds ``update``, ``solve`` and ``collect`` seconds, plus
            ``build`` in iteration 1.

        Raises
        ------
        ValueError
            If ``circuit`` omits a selected model, or from :meth:`_process_configs`.
        """
        common_config.make_scenario_dir()
        setup_control_loop_logging(common_config.output_folder / 'MAIN.log')
        logger.info('Starting %s run for scenario "%s"', self.label, common_config.scenario_name)
        configs = self._process_configs(common_config, remainder)

        unplaced = set(configs) - set(circuit)
        if unplaced:
            raise ValueError(
                f'circuit {[m.value for m in circuit]} omits selected model(s) '
                f'{sorted(m.value for m in unplaced)}'
            )
        # the run's circuit:  the selected models, in circuit order
        run_circuit = tuple(model for model in circuit if model in configs)
        exchange = self._build_exchange(run_circuit)
        sequencers: dict[ModelType, ModelSequencer[Any, Any, Any]] = {
            model: REGISTRY[model].sequencer_class(exchange) for model in run_circuit
        }
        logs = {m: common_config.output_folder / f'{m.value}.log' for m in run_circuit}
        build_seconds: dict[ModelType, float] = {}
        for model in run_circuit:
            start = perf_counter()
            self._in_model_log(
                model,
                logs[model],
                'build',
                sequencers[model].build_model,
                common_config,
                configs[model],
            )
            build_seconds[model] = perf_counter() - start

        tracker = ConvergenceTracker(self.config.epsilon, self.config.convergence_iterations)
        monitor = IterationMonitor(run_circuit, delta_mode=self.config.monitor_delta_mode)
        console = Console()
        accepted: dict[ModelType, list[UpdatePackage]] = {}
        all_results: dict[int, list[IterationResult]] = {}
        iteration = 1
        converged = False
        while not converged and iteration <= self.config.iteration_limit:
            results: list[IterationResult] = []
            for model in run_circuit:
                # TODO:  check the packages produced against exchange.expected, once it is decided
                #        how a missing or unexpected exchange feeds routing and the run status
                inbound = route_updates(accepted, run_circuit)[model]
                start = perf_counter()
                self._in_model_log(
                    model, logs[model], 'update', sequencers[model].update_model, inbound
                )
                update_seconds = perf_counter() - start
                result = self._in_model_log(
                    model, logs[model], 'solve', self.solve_iteration, sequencers[model]
                )
                result.timings['update'] = update_seconds
                if iteration == 1:
                    result.timings['build'] = build_seconds[model]
                results.append(result)
                # logged and accepted at once, so the next model in this iteration sees it, and a
                # later failure in the iteration still leaves this result in the log
                logger.info('\n%s', result.pprint(indent=2))
                accept_packages(result, accepted, iteration, logger)
            all_results[iteration] = results
            show_iteration(iteration, results, monitor, console, logger, log_results=False)
            # the monitor counts entries; this line gives the values behind them
            exchanged = format_exchange(
                exchange_summary(pkg for result in results for pkg in result.update_packages)
            )
            logger.info(exchanged)
            console.print(f'      {exchanged}', highlight=False)
            converged = tracker.update(results)
            log_progress(
                tracker, iteration, self.config.epsilon, self.config.iteration_limit, logger
            )
            iteration += 1

        status = final_status(
            converged,
            iteration - 1,
            self.config.iteration_limit,
            all_results.get(iteration - 1, []),
            logger,
        )

        # the models are still held, so their final solutions can be written
        for result in all_results.get(iteration - 1, []):
            if result.status is IterationStatus.ERROR:
                logger.error('%s: last solve failed, no results written', result.model_type.value)
                continue
            self._in_model_log(
                result.model_type,
                logs[result.model_type],
                'postprocess',
                sequencers[result.model_type].full_postprocess,
            )
        return status, all_results

    @staticmethod
    def _in_model_log(model: ModelType, log_file: Path, step: str, call: Any, *args: Any) -> Any:
        """Run one model step with its records in the model's own log, as a Jacobi worker does.

        An exception is logged to the model's log and to ``MAIN.log``, then re-raised, so a
        failed run leaves its traceback in both, as in the Jacobi iterator.

        Parameters
        ----------
        model : ModelType
            The model the step belongs to.
        log_file : Path
            The model's log, e.g. ``electricity.log``.
        step : str
            The step's name, for the log.
        call : callable
            The step.
        *args
            Passed to ``call``.

        Returns
        -------
        Any
            What ``call`` returns.
        """
        try:
            with _scenario_log(log_file):
                try:
                    return call(*args)
                except Exception:
                    logger.exception('%s %s raised; the run will stop', model.value, step)
                    raise
        except Exception:
            logger.exception('%s %s raised; stopping the run', model.value, step)
            raise
