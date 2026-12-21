"""
Created as part of the C-NEMS Project.

Written by:  J. F. Hyink
Written with:  Claude Opus 5.5 (Anthropic)
Contact:  jeff@westernspark.us
Created on:  12/11/26

The standalone myopic run mode:  each model in ``models_to_run`` runs on its own, solved window
by window over the summary years (see ``common/myopics/CEMM myopic flow.pdf``).
"""

import logging
from collections import deque
from collections.abc import Collection
from time import perf_counter
from typing import Any

from pydantic import ValidationError

from cnems.common.common_config import CommonConfig, ModelConfig
from cnems.common.database.connection import reset_scenario, set_run_status
from cnems.common.model_sequencer import IterationStatus
from cnems.common.models_modes import ModelType, resolve_models_to_run
from cnems.common.myopics.myopic_index import MyopicIndex, MyopicIndexer
from cnems.common.myopics.myopic_sequencer import MyopicModelSequencer
from cnems.common.myopics.myopic_status import MyopicStatus, MyopicStatusViewer, StatusInject
from cnems.drivers.run_log import start_run_log
from cnems.models.registry import REGISTRY, build_model_config

logger = logging.getLogger(__name__)


class StandaloneMyopicDriver:
    """Runs each selected model on its own, myopically.

    The driver owns the loop:  it walks a queue of :class:`MyopicIndex` windows, reverts a
    window the model's sequencer rejects (pushing the widened window to the front of the queue),
    and drives the sequencer's myopic hooks.  The sequencer decides what a status means
    (:meth:`MyopicModelSequencer.needs_reversion`) and what carries between windows.
    """

    def run(
        self, common_config: CommonConfig, remainder: dict[str, Any], debug: bool = False
    ) -> list[IterationStatus]:
        """Claim the output folder, start the run log, and run each selected model myopically.

        Every model's config is built and checked before any model runs, so a config problem
        fails the whole run up front, with each problem logged.  Then everything the results
        database holds under the scenario name, every model's results, is deleted, so the name
        holds only this run.  The scenario's ``run_status`` ends ``'complete'``, or ``'failed'``
        if a model's run raises.

        Parameters
        ----------
        common_config : CommonConfig
            Common run configuration with ``myopic`` settings, not yet holding an output folder.
        remainder : dict
            The config file's sections other than ``[common]``.
        debug : bool, optional
            Log at DEBUG rather than INFO.  False by default.

        Returns
        -------
        list of IterationStatus
            Each model's worst accepted window status
            (:meth:`MyopicModelSequencer.myopic_run_status`), in run order.

        Raises
        ------
        ValueError
            If a selected model is not registered, is not myopic-capable, or has a missing,
            invalid or unsupported config section.
        RuntimeError
            If a window fails even when reverted to the first analysis year.
        """
        models = resolve_models_to_run(common_config.models_to_run)
        # only electricity discounts costs
        start_run_log(common_config, debug=debug, discounts=ModelType.ELECTRICITY in models)
        runs = self._prepare(models, remainder)
        viewer = MyopicStatusViewer(common_config.summary_years)
        viewer.write_header()
        db_path, scenario = common_config.database_path, common_config.scenario_name
        reset_scenario(db_path, common_config)
        statuses: list[IterationStatus] = []
        try:
            for model_type, sequencer, model_config in runs:
                logger.info('Running %s standalone myopic', model_type)
                self.run_model(sequencer, model_type, common_config, model_config, viewer=viewer)
                # None only if the model had no windows, which leaves nothing to report
                if (status := sequencer.myopic_run_status()) is not None:
                    statuses.append(status)
        except Exception:
            set_run_status(db_path, scenario, 'failed')
            raise
        set_run_status(db_path, scenario, 'complete')
        return statuses

    @staticmethod
    def _prepare(
        models: list[ModelType], remainder: dict[str, Any]
    ) -> list[tuple[ModelType, MyopicModelSequencer[Any, Any, Any], ModelConfig]]:
        """Build each model's config and sequencer, checking both for a myopic run.

        Parameters
        ----------
        models : list of ModelType
            The resolved models to run.
        remainder : dict
            The config file's sections other than ``[common]``.

        Returns
        -------
        list of (ModelType, MyopicModelSequencer, ModelConfig)
            One entry per model, in run order.

        Raises
        ------
        ValueError
            If any model fails a check; every failure is logged first.
        """
        runs: list[tuple[ModelType, MyopicModelSequencer[Any, Any, Any], ModelConfig]] = []
        failed: list[ModelType] = []
        for model_type in models:
            try:
                model_config = build_model_config(model_type, remainder)
                sequencer = REGISTRY[model_type].sequencer_class()
                if not isinstance(sequencer, MyopicModelSequencer):
                    logger.error('%s: this model does not support myopic runs', model_type)
                    failed.append(model_type)
                    continue
                sequencer.check_myopic_config(model_config)
                runs.append((model_type, sequencer, model_config))
            # ValidationError is a ValueError, so it is caught first
            except ValidationError as e:
                logger.error('Invalid config for %s:\n%s', model_type, e)
                failed.append(model_type)
            except ValueError as e:
                logger.error('%s: %s', model_type, e)
                failed.append(model_type)
        if failed:
            msg = f'Config problems for {[m.value for m in failed]}; no models were run.'
            logger.error(msg)
            raise ValueError(msg + ' See log file for details.')
        return runs

    @staticmethod
    def run_model(
        sequencer: MyopicModelSequencer[Any, Any, Any],
        model_type: ModelType,
        common_config: CommonConfig,
        model_config: ModelConfig,
        viewer: MyopicStatusViewer | None = None,
    ) -> list[MyopicIndex]:
        """Solve one model window by window over the summary years.

        Parameters
        ----------
        sequencer : MyopicModelSequencer
            The model's sequencer; its ledger is opened (empty) on the run's database here.
        model_type : ModelType
            The model being run, for the viewer's row labels.
        common_config : CommonConfig
            Common run configuration with ``myopic`` settings.
        model_config : ModelConfig
            The model's config.
        viewer : MyopicStatusViewer, optional
            Shown each step as it starts; nothing is shown without one.

        Returns
        -------
        list of MyopicIndex
            The windows solved, in order, reverted ones included.

        Raises
        ------
        ValueError
            If ``common_config`` holds no ``myopic`` settings.
        RuntimeError
            If a window fails even when reverted to the first analysis year.
        """
        myopic = common_config.myopic
        if myopic is None:
            raise ValueError('a myopic run needs [common.myopic] settings')
        indexer = MyopicIndexer(
            common_config.summary_years, myopic_view=myopic.view, myopic_step=myopic.step
        )
        label = type(sequencer).__name__
        logger.info(
            '%s: %d myopic windows (view %d, step %d)',
            label,
            len(indexer.indexes),
            myopic.view,
            myopic.step,
        )
        sequencer.start_myopic_run(common_config)
        # generate all of the MI's from the indexer and queue them up
        queue: deque[MyopicIndex] = deque(indexer.indexes)
        solved: list[MyopicIndex] = []

        def show(years: Collection[int], step: MyopicStatus) -> None:
            """Show ``step`` starting over ``years``, if there is a viewer."""
            if viewer is not None:
                viewer.write_status(model_type, years, step)

        def inject(injection: StatusInject, base_year: int) -> None:
            """Show ``injection`` at ``base_year``, if there is a viewer."""
            if viewer is not None:
                viewer.write_inject(model_type, injection, base_year)

        while queue:
            mi = queue.popleft()
            window = mi.included_analysis_years
            start = perf_counter()
            logger.info('Processing window: %s', mi)
            if dropped := sequencer.rewind_ledger(mi):
                show(dropped, MyopicStatus.RWND)
            show(window, MyopicStatus.LOAD)
            # the carry is applied inside load_window; every window but one based at the first
            # analysis year follows an accepted window, so it has history to carry
            if mi.base_year != indexer.analysis_years[0]:
                show(window, MyopicStatus.UPDT)
            data = sequencer.load_window(common_config, model_config, mi)
            show(window, MyopicStatus.SOLV)
            sequencer.build_from_data(data)
            _, status = sequencer.solve_model()
            solved.append(mi)
            logger.info(
                '%s: window %s solved with status %s in %0.2f s',
                label,
                mi,
                status.name,
                perf_counter() - start,
            )
            if sequencer.needs_reversion(status):
                # manufacture a reverted MI from this one
                reverted = mi.revert()
                if reverted is None:
                    inject(StatusInject.FAIL_BACKSTOPPED, mi.base_year)
                    msg = f'{label}: window {mi} failed ({status.name}) and cannot be reverted'
                    logger.error(msg)
                    raise RuntimeError(msg)
                inject(
                    StatusInject.PENALTY_REVERT
                    if status is IterationStatus.PENALTY
                    else StatusInject.FAIL_REVERT,
                    mi.base_year,
                )
                logger.warning('%s: reverting window %s to %s', label, mi, reverted)
                queue.appendleft(reverted)
                continue
            if status is IterationStatus.PENALTY:
                inject(StatusInject.PENALTY_CONTINUE, mi.base_year)
            show(window, MyopicStatus.RCRD)
            sequencer.record_window(mi, status)
        sequencer.postprocess_myopic_run()
        return solved
