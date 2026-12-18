"""
Created as part of the C-NEMS Project.

Written by:  J. F. Hyink
Written with:  Claude Opus 5.5 (Anthropic)
Contact:  jeff@westernspark.us
Created on:  12/9/26

The per-model hooks a sequencer implements to support myopic execution.  The myopic loop itself
(walking the indexes, reverting on failure) belongs to an executor, which drives these hooks.

"""

import logging
from abc import abstractmethod

from cnems.common.common_config import CommonConfig, ModelConfig
from cnems.common.database.connection import register_scenario
from cnems.common.integrated_model import IntegratedModel
from cnems.common.model_sequencer import IterationStatus, ModelSequencer
from cnems.common.myopics.myopic_index import MyopicIndex
from cnems.common.myopics.myopic_ledger import MyopicLedger
from cnems.common.update_package import ExchangeSpec

logger = logging.getLogger(__name__)


class MyopicModelSequencer[ModelT: IntegratedModel, ConfigT: ModelConfig, DataT](
    ModelSequencer[ModelT, ConfigT, DataT]
):
    """A :class:`ModelSequencer` that can also be solved window by window (myopically).

    The executor owns the :class:`MyopicIndex` sequence and passes each window in; the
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
    def ledger_tables(self) -> list[str]:
        """The results-database tables this model carries between windows."""
        ...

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

        The scenario's rows in the ledger tables are cleared, so a run reusing a scenario name
        overwrites the earlier run's results.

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

    @abstractmethod
    def write_window(self, mi: MyopicIndex, status: IterationStatus) -> None:
        """Write the accepted window's results to the ledger and log its outcome."""
        ...

    @abstractmethod
    def postprocess_myopic_run(self) -> None:
        """Process the results of the whole myopic run."""
        ...
