"""
Created as part of the C-NEMS Project.

Written by:  J. F. Hyink
Contact:  jeff@westernspark.us
Created on:  12/3/26

Base class for a by-model "ledger" interface to class that will hold
data needed to maintain/monitor state of model under myopic iteration

Dev Note:  As project grows, this may need to transition into a database
           or file-based cache, but currently "the whole data structure"
           for electricity model is only ~1GB

"""

from abc import ABC, abstractproperty


class MyopicLedger(ABC):
    """A ledger for holding state information during myopic iteration."""

    @abstractproperty
    def placeholder(self):
        """A placeholder for this ledger."""
