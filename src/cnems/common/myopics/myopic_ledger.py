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

from collections import defaultdict
from collections.abc import Iterable


class MyopicLedger:
    """A ledger/cache for holding state information during myopic iteration.

    Noting that when working with myopic ops, it is most efficient to hold data
    primarily indexed by year so that we can easily move forward/back as needed

    Note:  if this gets clunky, the refactor to use a caching DB or disc cache etc.
           are likely next steps
    """

    def __init__(self) -> None:
        """Initialize the ledger with empty cache."""
        self.tracked_years: set[int] = set()
        self.data: dict[tuple[int, str], dict] = defaultdict(dict)

    def update(self, year: int, name: str, data: dict) -> None:
        """Update the cache by overwriting to this year/name, and track the year."""
        self.data[(year, name)] = data
        self.tracked_years.add(year)

    def read(self, year: int, name: str) -> dict:
        """Read the data from the ledger by year/name."""
        return self.data[(year, name)]

    def clear_all(self) -> None:
        """Clear all data from the ledger."""
        self.tracked_years.clear()
        self.data.clear()

    def drop_years(self, years: Iterable[int]) -> None:
        """Drop the data from the ledger for all given years."""
        for year in years:
            self.drop_year(year)

    def drop_year(self, year: int) -> None:
        """Drop the data from the ledger by year."""
        self.tracked_years.discard(year)
        # listed first:  popping while iterating the keys view would raise
        year_keys = [key for key in self.data if key[0] == year]
        for year_key in year_keys:
            self.data.pop(year_key)
