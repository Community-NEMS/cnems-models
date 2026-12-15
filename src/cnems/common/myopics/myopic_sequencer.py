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
    to the next (the flowchart's Dynamic Data).

    Type Parameters
    ---------------
    ModelT, ConfigT, DataT
        As for :class:`ModelSequencer`.
    """

    def __init__(self, exchange: ExchangeSpec | None = None) -> None:
        """Initialize the base sequencer state and an empty ledger.

        Parameters
        ----------
        exchange : ExchangeSpec, optional
            Passed to :class:`ModelSequencer`.
        """
        super().__init__(exchange)
        self._ledger: MyopicLedger = MyopicLedger()

    @property
    def ledger(self) -> MyopicLedger:
        """The decisions carried between windows, keyed by analysis year."""
        return self._ledger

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
        stale = sorted(year for year in self._ledger.tracked_years if year >= mi.base_year)
        self._ledger.drop_years(stale)
        return stale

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

    @abstractmethod
    def update_ledger(self, mi: MyopicIndex) -> None:
        """Record the solved window's year-over-year decisions in the ledger."""
        ...

    @abstractmethod
    def capture_window_results(self, mi: MyopicIndex, status: IterationStatus) -> None:
        """Capture the outputs of an accepted window."""
        ...

    @abstractmethod
    def postprocess_myopic_results(self) -> None:
        """Process the results of the whole myopic run."""
        ...
