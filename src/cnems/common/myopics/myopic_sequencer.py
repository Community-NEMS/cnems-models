"""
Created as part of the C-NEMS Project.

Written by:  J. F. Hyink
Written with:  Claude Opus 5.5 (Anthropic)
Contact:  jeff@westernspark.us
Created on:  12/9/26

The per-model hooks a sequencer implements to support myopic execution.  The myopic loop itself
(walking the indexes, reverting on failure) belongs to a driver, which drives these hooks.

"""

import logging
from abc import abstractmethod
from collections.abc import Mapping, Sequence

from pyomo.core.base.block import BlockData
from pyomo.environ import value

from cnems.common.common_config import CommonConfig, ModelConfig
from cnems.common.database.connection import register_scenario, write_objective
from cnems.common.integrated_model import IntegratedModel
from cnems.common.model_sequencer import IterationStatus, ModelSequencer
from cnems.common.models_modes import ModelType
from cnems.common.myopics.myopic_index import MyopicIndex
from cnems.common.myopics.myopic_ledger import MyopicLedger
from cnems.common.update_package import ExchangeSpec

logger = logging.getLogger(__name__)


class MyopicModelSequencer[ModelT: IntegratedModel, ConfigT: ModelConfig, DataT](
    ModelSequencer[ModelT, ConfigT, DataT]
):
    """A :class:`ModelSequencer` that can also be solved window by window (myopically).

    The driver owns the :class:`MyopicIndex` sequence and passes each window in; the
    sequencer owns its :class:`MyopicLedger`, the record of decisions that carry from one window
    to the next (the flowchart's Dynamic Data), stored in the results database.

    Type Parameters
    ---------------
    ModelT, ConfigT, DataT
        As for :class:`ModelSequencer`.
    """

    def __init__(self, exchange: ExchangeSpec | None = None) -> None:
        """Initialize the base sequencer state; the ledger is opened by :meth:`start_myopic_run`.

        Parameters
        ----------
        exchange : ExchangeSpec, optional
            Passed to :class:`ModelSequencer`.
        """
        super().__init__(exchange)
        self._ledger: MyopicLedger | None = None
        # status of each accepted window, by base year; pruned with the ledger on a rewind
        self._window_status: dict[int, IterationStatus] = {}

    @property
    def ledger(self) -> MyopicLedger:
        """The decisions carried between windows, keyed by analysis year.

        Raises
        ------
        RuntimeError
            If accessed before :meth:`start_myopic_run`.
        """
        if self._ledger is None:
            raise RuntimeError('No ledger yet; call start_myopic_run() first.')
        return self._ledger

    @property
    @abstractmethod
    def model_type(self) -> ModelType:
        """The model this sequencer runs, as named in the results database."""
        ...

    @property
    @abstractmethod
    def ledger_variables(self) -> Mapping[str, tuple[str, Sequence[str]]]:
        """The model components each accepted window writes, and where.

        Keyed by component name (a ``Var`` or ``Expression`` on :attr:`model`), each value is the
        results table and the column names of the component's index, in index order.
        """
        ...

    @property
    def ledger_tables(self) -> list[str]:
        """The results-database tables the ledger owns:  those of :attr:`ledger_variables`."""
        return [table for table, _ in self.ledger_variables.values()]

    @property
    def window_status(self) -> dict[int, IterationStatus]:
        """Solve status of each accepted window still standing, by base year."""
        return dict(self._window_status)

    def myopic_run_status(self) -> IterationStatus | None:
        """The worst status among the accepted windows (the highest ``IterationStatus`` value).

        Returns
        -------
        IterationStatus | None
            None if no window has been accepted.
        """
        statuses = self._window_status.values()
        return max(statuses, key=lambda status: status.value) if statuses else None

    def start_myopic_run(self, common_config: CommonConfig) -> None:
        """Register the scenario and open an empty ledger on the run's database.

        The scenario's rows in this model's ledger tables are cleared.  Under
        :meth:`StandaloneMyopicDriver.run` the scenario has already been reset, every model's
        results included, so this matters only when the model is run on its own (``run_model``).

        Parameters
        ----------
        common_config : CommonConfig
            Common run configuration; gives the database path and scenario name.
        """
        register_scenario(common_config.database_path, common_config)
        self._ledger = MyopicLedger(
            common_config.database_path, common_config.scenario_name, self.ledger_tables
        )
        self._ledger.clear_all()
        self._window_status.clear()

    def check_myopic_config(self, model_config: ConfigT) -> None:
        """Reject model settings a myopic run does not support.  Accepts everything by default.

        Raises
        ------
        ValueError
            In an override, if ``model_config`` holds an unsupported setting.
        """

    def rewind_ledger(self, mi: MyopicIndex) -> list[int]:
        """Drop the ledger's years from ``mi.base_year`` on, which ``mi`` is about to re-solve.

        Called before each window, so the one rule covers a forward step, overlapping windows
        (``step < view``) and a reverted window.

        Returns
        -------
        list[int]
            The years dropped, sorted; empty if the ledger held none.
        """
        for base_year in [y for y in self._window_status if y >= mi.base_year]:
            del self._window_status[base_year]
        return self.ledger.drop_years(mi.base_year)

    def needs_reversion(self, status: IterationStatus) -> bool:
        """Whether a window solved with ``status`` must be reverted rather than accepted.

        ``ERROR`` always reverts; ``PENALTY`` reverts when ``myopic.unmet_load_reversion`` is set.

        Raises
        ------
        RuntimeError
            If the common config holds no ``myopic`` settings.
        """
        myopic = self.common_config.myopic
        if myopic is None:
            raise RuntimeError('needs_reversion called without [common.myopic] settings')
        match status:
            case IterationStatus.ERROR:
                return True
            case IterationStatus.PENALTY:
                return myopic.unmet_load_reversion
            case _:
                return False

    @abstractmethod
    def load_window(
        self, common_config: CommonConfig, model_config: ConfigT, mi: MyopicIndex
    ) -> DataT:
        """Load the model's data for ``mi.included_analysis_years``, adjusted by the ledger.

        Retains the configs, as :meth:`build_model` does.
        """
        ...

    @abstractmethod
    def build_from_data(self, data: DataT) -> ModelT:
        """Build (and retain as :attr:`model`) a model from already-loaded data."""
        ...

    def record_window(self, mi: MyopicIndex, status: IterationStatus) -> None:
        """Record an accepted window:  its status here, and its results via :meth:`write_window`.

        Parameters
        ----------
        mi : MyopicIndex
            The window just accepted.
        status : IterationStatus
            Its solve status.
        """
        self._window_status[mi.base_year] = status
        self.write_window(mi, status)

    def write_window(self, mi: MyopicIndex, status: IterationStatus) -> None:
        """Write the accepted window's :attr:`ledger_variables` to the ledger and log its outcome.

        Every index of each component is written, one row per index in the window's analysis
        years.  A component the model lacks under its switches is skipped.  Extend this (calling
        ``super()``) to write results that are not component values, such as duals.

        Parameters
        ----------
        mi : MyopicIndex
            The window just accepted.
        status : IterationStatus
            Its solve status.
        """
        model = self.model
        if not isinstance(model, BlockData):
            raise TypeError(f'write_window needs a pyomo model, not {type(model).__name__}')
        for name, (table, index_columns) in self.ledger_variables.items():
            component = model.component(name)
            # some components are not present, depending on gates/switches...
            if component is None:
                continue
            rows = (
                (*(idx if isinstance(idx, tuple) else (idx,)), value(v, exception=False))
                for idx, v in component.items()
            )
            self.ledger.write(table, [*index_columns, name], rows)
        logger.info(
            'Myopic window %s accepted:  status %s, objective %0.2f',
            mi,
            status.name,
            self.get_objective_value(),
        )

    def postprocess_myopic_run(self) -> None:
        """Write the run's ``objective_results`` row:  its worst window status, no objective.

        A myopic run has no whole-run objective (the window objectives overlap when ``view``
        exceeds ``step``), so ``objective`` is NULL; each window's objective is logged as it is
        accepted.
        """
        status = self.myopic_run_status()
        write_objective(
            self.common_config.database_path,
            self.common_config.scenario_name,
            self.model_type.value,
            status.name if status else 'NONE',
            None,
        )
        logger.info(
            '%s myopic run complete:  status %s',
            self.model_type.value,
            status.name if status else None,
        )
