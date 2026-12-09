"""
Created as part of the C-NEMS Project.

Written by:  J. F. Hyink
Contact:  jeff@westernspark.us
Created on:  12/9/26

First trial of a basic interface for myopic execution

"""

from abc import ABC, abstractmethod, abstractproperty

from cnems.common.myopics.myopic_index import MyopicIndex


class MyopicSequencer(ABC):
    """Sequencer that is capable of supporting myopic execution."""

    @abstractproperty
    def _ledger(self):
        """The ledger for this sequencer."""
        raise NotImplementedError()

    @abstractproperty
    def MI(self):
        """The current Myopic index."""
        raise NotImplementedError()

    @abstractmethod
    def load_data(self, mi: MyopicIndex) -> None:
        """Load data for this MyopicIndex."""
        raise NotImplementedError()

    @abstractmethod
    def update_ledger(self) -> None:
        """Update the ledger for a completed run for the model, MI used."""
        raise NotImplementedError()

    @abstractmethod
    def update_data(self) -> None:
        """Update the data for current MI based on ledger values."""
        raise NotImplementedError()

    @abstractmethod
    def revert(self) -> None:
        """Revert the myopic process due to failed solve."""
        raise NotImplementedError()

    @abstractmethod
    def postprocess_myopic_results(self) -> None:
        """Process the results of the myopic execution."""
        raise NotImplementedError()
