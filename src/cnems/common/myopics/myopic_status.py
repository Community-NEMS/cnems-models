"""
Created as part of the C-NEMS Project.

Written by:  J. F. Hyink
Written with:  Claude Opus 5.5 (Anthropic)
Contact:  jeff@westernspark.us
Created on:  12/14/26

Viewer for myopic solve status to "track the action"

"""

import enum
import sys
from collections.abc import Collection, Iterable
from enum import Enum
from typing import TextIO

from cnems.common.models_modes import ModelType


@enum.unique
class MyopicStatus(Enum):
    """Status for myopic processes."""

    RWND = enum.auto()
    LOAD = enum.auto()
    UPDT = enum.auto()
    SOLV = enum.auto()
    RCRD = enum.auto()


@enum.unique
class StatusInject(Enum):
    """Status + string injection for viewer."""

    FAIL_REVERT = 'Failed Solve:  Reverting'
    FAIL_BACKSTOPPED = 'Failed Solve:  Unable to revert (backstopped)'
    PENALTY_REVERT = 'Solved in PENALTY status:  Reverting (config option)'
    PENALTY_CONTINUE = 'Solved in PENALTY status:  Continuing (config option)'


# 4-letter row labels, one per model that can run myopically
MODEL_ABBREVS: dict[ModelType, str] = {
    ModelType.ELECTRICITY: 'ELEC',
    ModelType.NATURAL_GAS: 'NGAS',
    ModelType.MAGIC: 'MAGC',
    ModelType.MAGIC_HSM: 'MHSM',
}


class MyopicStatusViewer:
    """Viewer for myopic solve status:  one column per analysis year, one row per step.

    Rows scroll; nothing is overwritten.  Every row starts with the model's 4-letter abbreviation
    (:data:`MODEL_ABBREVS`), then a 4-wide cell per analysis year, cells ``YEAR_SPACING`` apart.
    """

    TITLE = 'Myopic Iteration Status'
    YEAR_SPACING = 4
    CELL_WIDTH = 4

    def __init__(self, years: Iterable[int], stream: TextIO | None = None) -> None:
        """Set the year axis.

        Parameters
        ----------
        years : Iterable[int]
            The analysis years, one column each; sorted on intake.
        stream : TextIO, optional
            Where rows are written; ``sys.stdout`` (looked up at each write) by default.

        Raises
        ------
        ValueError
            If ``years`` is empty or repeats a year.
        """
        self.years: tuple[int, ...] = tuple(sorted(years))
        if not self.years:
            raise ValueError('the year axis needs at least one year')
        if len(set(self.years)) != len(self.years):
            raise ValueError(f'the year axis repeats a year: {self.years}')
        self._column: dict[int, int] = {year: i for i, year in enumerate(self.years)}
        self._stream = stream

    @property
    def _prefix_width(self) -> int:
        """Width of the label column, spacing included."""
        return self.CELL_WIDTH + self.YEAR_SPACING

    @property
    def _right_margin(self) -> int:
        """Character position just past the last year cell."""
        n = len(self.years)
        return self._prefix_width + n * self.CELL_WIDTH + (n - 1) * self.YEAR_SPACING

    def _col_start(self, year: int) -> int:
        """Character position where ``year``'s cell starts."""
        return self._prefix_width + self._column[year] * (self.CELL_WIDTH + self.YEAR_SPACING)

    def _write(self, line: str) -> None:
        """Write one row, trailing blanks stripped."""
        stream = self._stream if self._stream is not None else sys.stdout
        stream.write(line.rstrip() + '\n')
        stream.flush()

    def _check_years(self, years: Collection[int]) -> None:
        """Raise ``ValueError`` unless ``years`` is a non-empty subset of the axis."""
        if not years:
            raise ValueError('no years given for the status row')
        if bogus := sorted(set(years) - set(self.years)):
            raise ValueError(f'years {bogus} are not on the year axis {self.years}')

    @staticmethod
    def _label(model: ModelType) -> str:
        """The model's row label; raises ``ValueError`` for a model without one."""
        try:
            return MODEL_ABBREVS[model]
        except KeyError:
            raise ValueError(f'no status abbreviation for model {model}') from None

    def write_header(self) -> None:
        """Write a spacer, :attr:`TITLE` centered over the years, a spacer, and the year axis."""
        self._write('')
        width = self._right_margin - self._prefix_width
        self._write(' ' * self._prefix_width + self.TITLE.center(width))
        self._write('')
        self.write_year_axis()

    def write_year_axis(self) -> None:
        """Write the horizontal year axis, then a blank row."""
        gap = ' ' * self.YEAR_SPACING
        self._write(
            ' ' * self._prefix_width + gap.join(f'{y:<{self.CELL_WIDTH}}' for y in self.years)
        )
        self._write('')

    def write_status(self, model: ModelType, years: Collection[int], status: MyopicStatus) -> None:
        """Write ``status``'s code in each of ``years``' columns.

        Raises
        ------
        ValueError
            If ``years`` is empty or holds a year not on the axis, or ``model`` has no label.
        """
        self._check_years(years)
        label = self._label(model)
        gap = ' ' * self.YEAR_SPACING
        cells = (status.name if y in years else ' ' * self.CELL_WIDTH for y in self.years)
        self._write(label.ljust(self._prefix_width) + gap.join(cells))

    def write_inject(self, model: ModelType, injection: StatusInject, base_year: int) -> None:
        """Write ``injection``'s text, starting in ``base_year``'s column.

        The text is shifted left (not before the first year column) so it ends by the right margin
        of the year axis, and shortened in the middle if even that is too narrow.

        Raises
        ------
        ValueError
            If ``base_year`` is not on the axis, or ``model`` has no label.
        """
        self._check_years([base_year])
        label = self._label(model)
        text = injection.value
        room = self._right_margin - self._prefix_width
        if len(text) > room:
            keep = room - 1
            text = text[: (keep + 1) // 2] + '…' + text[len(text) - keep // 2 :]
        start = max(
            self._prefix_width, min(self._col_start(base_year), self._right_margin - len(text))
        )
        self._write(label.ljust(self._prefix_width) + ' ' * (start - self._prefix_width) + text)


if __name__ == '__main__':
    # TODO:  throw-away demo; remove once the viewer settles.  Replays the executor's loop (rewind
    #        rule, carry, reversion) on a simulated ledger, failing the windows whose base years
    #        are in FAIL_ONCE on their first try.
    from collections import deque

    from cnems.common.myopics.myopic_index import MyopicIndex, MyopicIndexer

    YEARS = [2030, 2035, 2040, 2045, 2050, 2055]
    VIEW, STEP = 3, 1
    FAIL_ONCE = {2040}
    MODEL = ModelType.ELECTRICITY

    indexer = MyopicIndexer(YEARS, myopic_view=VIEW, myopic_step=STEP)
    viewer = MyopicStatusViewer(indexer.analysis_years)
    viewer.write_header()

    ledger: set[int] = set()
    queue: deque[MyopicIndex] = deque(indexer.indexes)
    while queue:
        mi = queue.popleft()
        if dropped := sorted(y for y in ledger if y >= mi.base_year):
            ledger -= set(dropped)
            viewer.write_status(MODEL, dropped, MyopicStatus.RWND)
        viewer.write_status(MODEL, mi.included_analysis_years, MyopicStatus.LOAD)
        if ledger:  # every year left is before the base year, so there is a carry
            viewer.write_status(MODEL, mi.included_analysis_years, MyopicStatus.UPDT)
        viewer.write_status(MODEL, mi.included_analysis_years, MyopicStatus.SOLV)
        if mi.base_year in FAIL_ONCE:
            FAIL_ONCE.discard(mi.base_year)
            reverted = mi.revert()
            if reverted is None:
                viewer.write_inject(MODEL, StatusInject.FAIL_BACKSTOPPED, mi.base_year)
                break
            viewer.write_inject(MODEL, StatusInject.FAIL_REVERT, mi.base_year)
            queue.appendleft(reverted)
            continue
        viewer.write_status(MODEL, mi.included_analysis_years, MyopicStatus.RCRD)
        ledger |= set(mi.included_analysis_years)
