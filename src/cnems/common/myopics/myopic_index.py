"""
Created as part of the C-NEMS Project.

Written by:  J. F. Hyink
Contact:  jeff@westernspark.us
Created on:  11/7/26

``MyopicIndex`` holds the key years for one myopic iteration and can revert itself to an
earlier base year; ``MyopicIndexer`` generates the forward sequence of indexes.
"""

import logging
from collections.abc import Collection, Iterator
from dataclasses import dataclass

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class MyopicIndex:
    """
    Time indexing for one myopic iteration.

    Reversion is done here (``revert``) rather than in ``MyopicIndexer``, so a fixed forward
    sequence can be generated once and kept while individual indexes are widened.  Frozen with
    tuple fields, so it is hashable.

    Attributes
    ----------
    status_year : int | None
        Analysis year just before ``base_year``; ``None`` when ``base_year`` is the first
        analysis year.
    base_year : int
        First analysis year optimized in this iteration.
    step_year : int | None
        Analysis year the next iteration starts at; ``None`` when there is no further step.
    last_year : int
        Last analysis year optimized in this iteration.
    included_analysis_years : tuple[int, ...]
        Sorted analysis years from ``base_year`` through ``last_year``, inclusive.
    _all_years : tuple[int, ...]
        Sorted analysis years, all of them, used by ``revert``.
    """

    status_year: int | None
    base_year: int
    step_year: int | None
    last_year: int
    included_analysis_years: tuple[int, ...]
    _all_years: tuple[int, ...]

    def __post_init__(self) -> None:
        """
        Check the years for consistency.

        Raises
        ------
        TypeError
            If ``included_analysis_years`` or ``_all_years`` is not a tuple.
        ValueError
            If ``included_analysis_years`` or ``_all_years`` is unsorted, if
            ``included_analysis_years`` is not contained in ``_all_years`` or does not start at
            ``base_year`` and end at ``last_year``, or if ``status_year`` is not before
            ``base_year``.
        """
        for name in ('included_analysis_years', '_all_years'):
            value = getattr(self, name)
            if not isinstance(value, tuple):
                raise TypeError(f'{name} must be a tuple, got {type(value).__name__}: {value}')
        if self.included_analysis_years != tuple(sorted(self.included_analysis_years)):
            raise ValueError(
                f'Included analysis years are not sorted: {self.included_analysis_years}'
            )
        if self._all_years != tuple(sorted(self._all_years)):
            raise ValueError(f'All analysis years are not sorted: {self._all_years}')
        if not set(self.included_analysis_years) <= set(self._all_years):
            raise ValueError(
                'Included analysis years are not contained in '
                f'all analysis years: {set(self._all_years)}'
            )
        if self.base_year != self.included_analysis_years[0]:
            raise ValueError(
                f'Base year {self.base_year} != first analysis year '
                f'{self.included_analysis_years[0]}'
            )
        if self.status_year and self.status_year >= self.base_year:
            raise ValueError(f'Status year {self.status_year} >= base year {self.base_year}')
        if self.last_year != self.included_analysis_years[-1]:
            raise ValueError(
                f'Last year {self.last_year} != last analysis year '
                f'{self.included_analysis_years[-1]}'
            )

    def __repr__(self) -> str:
        """Compact representation of the ``MyopicIndex``."""
        return (
            f'MI(status={self.status_year}, base={self.base_year}, step={self.step_year}, '
            f'last={self.last_year}, yrs={self.included_analysis_years})'
        )

    def __str__(self) -> str:
        """Same as ``__repr__``."""
        return self.__repr__()

    def revert(self) -> MyopicIndex | None:
        """
        Widen this index back by one analysis year.

        ``status_year`` and ``base_year`` move back one analysis year; ``step_year`` and
        ``last_year`` are kept, so forward movement resumes at the original step year.

        Returns
        -------
        MyopicIndex | None
            The widened index, or ``None`` if ``base_year`` is already the first analysis year.

        Raises
        ------
        ValueError
            If ``status_year`` is not in ``_all_years``.
        """
        if not self.status_year:
            # we are already at origin, cannot back up further
            return None
        try:
            # dev note:  using index() here because it is infrequently used, tuple is small
            #            and it is simpler than carrying more baggage...
            status_idx = self._all_years.index(self.status_year)
        except ValueError as e:
            raise ValueError('problem locating status year in all analysis years') from e
        if status_idx == 0:
            # set to None, we have backed up to origin
            status_year = None
            base_year = self._all_years[0]
        else:
            status_year = self._all_years[status_idx - 1]
            base_year = self._all_years[status_idx]
        last_idx = self._all_years.index(self.last_year)
        return MyopicIndex(
            status_year=status_year,
            base_year=base_year,
            step_year=self.step_year,
            last_year=self.last_year,
            included_analysis_years=self._all_years[status_idx : last_idx + 1],
            _all_years=self._all_years,
        )


class MyopicIndexer:
    """
    The fixed forward sequence of ``MyopicIndex`` objects for a set of analysis years.

    The sequence is built once, on construction, and held in ``indexes``; iterating the indexer
    iterates that tuple, so it can be repeated.  Reversion is done on the individual indexes
    (``MyopicIndex.revert``) and does not change the sequence.
    """

    def __init__(
        self, analysis_years: Collection[int], myopic_view: int = 1, myopic_step: int = 1
    ) -> None:
        """
        Initialize the ``MyopicIndexer`` and build its sequence of indexes.

        Parameters
        ----------
        analysis_years : Collection[int]
            The years to iterate over; sorted on intake.
        myopic_view : int, default 1
            Number of analysis years optimized in each iteration, including ``base_year``.
            Must be ``>= myopic_step``.
        myopic_step : int, default 1
            Number of analysis years to advance between iterations. Must be ``>= 1``.

        Raises
        ------
        ValueError
            If ``myopic_step < 1``, ``myopic_view < myopic_step``, or there are fewer than two
            analysis years.
        """
        if myopic_view < 0 or myopic_view < myopic_step:
            raise ValueError(f'invalid myopic view: {myopic_view} with step {myopic_step}')
        if myopic_step < 1:
            raise ValueError(f'invalid myopic step: {myopic_step}')
        self._analysis_years: tuple[int, ...] = tuple(sorted(analysis_years))
        self.num_years: int = len(self._analysis_years)
        if self.num_years < 2:
            raise ValueError(f'invalid number of analysis years: {self.num_years}')

        self.myopic_view: int = myopic_view
        self.myopic_step: int = myopic_step

        self.indexes: tuple[MyopicIndex, ...] = tuple(
            self._build(base_idx) for base_idx in range(0, self.num_years, self.myopic_step)
        )

    @property
    def analysis_years(self) -> tuple[int, ...]:
        """All analysis years, sorted."""
        return self._analysis_years

    def __iter__(self) -> Iterator[MyopicIndex]:
        """
        Iterate the sequence of indexes from the start.

        Returns
        -------
        Iterator[MyopicIndex]
            An iterator over ``indexes``.
        """
        return iter(self.indexes)

    def _build(self, base_idx: int) -> MyopicIndex:
        """
        Build the ``MyopicIndex`` whose base year is at ``base_idx``.

        Parameters
        ----------
        base_idx : int
            Position of ``base_year`` in the sorted analysis years.

        Returns
        -------
        MyopicIndex
        """
        step_idx = base_idx + self.myopic_step
        last_idx = min(base_idx + self.myopic_view - 1, self.num_years - 1)
        return MyopicIndex(
            status_year=self._analysis_years[base_idx - 1] if base_idx > 0 else None,
            base_year=self._analysis_years[base_idx],
            step_year=self._analysis_years[step_idx] if step_idx < self.num_years else None,
            last_year=self._analysis_years[last_idx],
            included_analysis_years=self._analysis_years[base_idx : last_idx + 1],
            _all_years=self._analysis_years,
        )
