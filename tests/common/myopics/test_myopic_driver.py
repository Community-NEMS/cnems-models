"""
Created as part of the C-NEMS Project.

Written by:  J. F. Hyink
Written with:  Claude Opus 5.5 (Anthropic)
Contact:  jeff@westernspark.us
Created on:  12/18/26

Tests for the standalone myopic loop (StandaloneMyopicDriver.run_model) driving a stub
sequencer whose solve statuses are scripted, so reversion and the ledger rewind can be exercised
without a solver.

"""

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest

from cnems.common.common_config import CommonConfig
from cnems.common.model_sequencer import IterationStatus
from cnems.common.models_modes import ModelType
from cnems.common.myopics.myopic_index import MyopicIndex
from cnems.common.myopics.myopic_sequencer import MyopicModelSequencer
from cnems.drivers.standalone_myopic import StandaloneMyopicDriver

YEARS = [2030, 2031, 2032, 2033]
ERROR, PENALTY, BEST = IterationStatus.ERROR, IterationStatus.PENALTY, IterationStatus.BEST


class StubSequencer(MyopicModelSequencer[Any, Any, Any]):
    """Solves nothing:  each window's status comes from ``script``, by base year.

    ``script[base_year]`` lists the statuses of successive solves of windows based there; any
    solve beyond the list is BEST.  Each accepted window writes one ``unmet_load`` row per year.
    """

    def __init__(self, script: Mapping[int, Sequence[IterationStatus]] | None = None) -> None:
        """Hold the script; see the class docstring."""
        super().__init__()
        self._script = {year: list(statuses) for year, statuses in (script or {}).items()}
        self._mi: MyopicIndex | None = None

    @property
    def model_type(self) -> ModelType:
        """Stands in for electricity."""
        return ModelType.ELECTRICITY

    @property
    def ledger_variables(self) -> dict[str, tuple[str, list[str]]]:
        """The one table the stub writes."""
        return {'unmet_load': ('unmet_load', ['region', 'year', 'hour'])}

    def load_window(self, common_config: CommonConfig, model_config: Any, mi: MyopicIndex) -> None:
        """Retain the config and window."""
        self._common_config = common_config
        self._mi = mi

    def build_from_data(self, data: Any) -> None:
        """Nothing to build."""

    def solve_model(self, **kwargs) -> tuple[ModelType, IterationStatus]:
        """Return the next scripted status for the window's base year."""
        assert self._mi is not None
        statuses = self._script.get(self._mi.base_year, [])
        return ModelType.ELECTRICITY, statuses.pop(0) if statuses else BEST

    def write_window(self, mi: MyopicIndex, status: IterationStatus) -> None:
        """Write one row per year of the window."""
        self.ledger.write(
            'unmet_load',
            ('region', 'year', 'hour', 'unmet_load'),
            [('R1', year, 1, 0.0) for year in mi.included_analysis_years],
        )

    def postprocess_myopic_run(self) -> None:
        """Nothing to do."""

    # ---- unused ModelSequencer hooks ----
    def build_model(self, *args, **kwargs) -> None:
        """Unused."""
        raise NotImplementedError

    def update_model(self, *args, **kwargs) -> None:
        """Unused."""
        raise NotImplementedError

    def full_postprocess(self, **kwargs) -> None:
        """Unused."""
        raise NotImplementedError

    def iteration_postprocess(self, **kwargs) -> None:
        """Unused."""
        raise NotImplementedError

    @property
    def reader(self) -> Any:
        """Unused."""
        raise NotImplementedError

    @property
    def writer(self) -> Any:
        """Unused."""
        raise NotImplementedError

    def get_objective_value(self) -> float | None:
        """Unused."""
        return None


def myopic_config(
    tmp_path: Path, years: list[int] = YEARS, unmet_load_reversion: bool = False
) -> CommonConfig:
    """A view-1, step-1 myopic ``CommonConfig`` over ``years``, its database in ``tmp_path``."""
    (tmp_path / 'residential').mkdir(exist_ok=True)
    return CommonConfig(
        mode='standalone myopic',
        models_to_run=['electricity'],
        common_data_path=tmp_path / 'input',
        residential_data_path=tmp_path / 'residential',
        output_path=tmp_path / 'output',
        database_path=tmp_path / 'results.sqlite',
        scenario_name='stub_run',
        temporal_resolution='default',
        summary_years=years,
        myopic={'view': 1, 'step': 1, 'unmet_load_reversion': unmet_load_reversion},
    )


def run(sequencer: StubSequencer, common_config: CommonConfig) -> list[tuple[int, ...]]:
    """Run the stub myopically; return each solved window's years, in order."""
    solved = StandaloneMyopicDriver.run_model(
        sequencer, ModelType.ELECTRICITY, common_config, model_config=None
    )
    return [mi.included_analysis_years for mi in solved]


def recorded_years(sequencer: StubSequencer) -> list[int]:
    """The years the stub's ledger ends holding, sorted."""
    return sorted(year for (year,) in sequencer.ledger.read('unmet_load', ('year',)))


def test_failed_window_reverts_and_run_continues(tmp_path: Path) -> None:
    """A failed window is widened back one year, then the run steps on.

    The objective of this test is to show the reversion path of the loop:  the 2032 window
    fails, so it is solved again as 2031-2032 (taking back 2031, whose rows are rewound and
    rewritten), the run resumes at 2033, and the ledger ends holding each year once.  The
    replaced 2031 window's status is dropped with it.
    """
    sequencer = StubSequencer({2032: [ERROR]})

    windows = run(sequencer, myopic_config(tmp_path))

    assert windows == [(2030,), (2031,), (2032,), (2031, 2032), (2033,)]
    assert recorded_years(sequencer) == YEARS
    assert sorted(sequencer.window_status) == [2030, 2031, 2033]
    assert sequencer.myopic_run_status() is BEST


def test_failure_at_first_year_stops_the_run(tmp_path: Path) -> None:
    """A window that fails at the first analysis year can't be widened, so the run stops.

    The objective of this test is to show the backstop:  with no earlier year to revert to, a
    failed first window raises rather than looping or stepping on.
    """
    with pytest.raises(RuntimeError, match='cannot be reverted'):
        run(StubSequencer({2030: [ERROR]}), myopic_config(tmp_path))


@pytest.mark.parametrize(
    ('unmet_load_reversion', 'expected_windows', 'expected_status'),
    [
        (True, [(2030,), (2031,), (2030, 2031), (2032,), (2033,)], BEST),
        (False, [(2030,), (2031,), (2032,), (2033,)], PENALTY),
    ],
    ids=['reverted', 'accepted'],
)
def test_penalty_follows_unmet_load_reversion(
    tmp_path: Path,
    unmet_load_reversion: bool,
    expected_windows: list[tuple[int, ...]],
    expected_status: IterationStatus,
) -> None:
    """A PENALTY solve is reverted or accepted as ``unmet_load_reversion`` says.

    The objective of this test is to show both settings of ``unmet_load_reversion`` on a PENALTY
    solve at 2031:  on, the window is widened and re-solved (cleanly) like a failure; off, it is
    accepted, and the run's status reports the PENALTY.
    """
    sequencer = StubSequencer({2031: [PENALTY]})

    windows = run(sequencer, myopic_config(tmp_path, unmet_load_reversion=unmet_load_reversion))

    assert windows == expected_windows
    assert sequencer.myopic_run_status() is expected_status
