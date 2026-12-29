"""
Created as part of the C-NEMS Project.

Written by:  J. F. Hyink
Written with:  Claude Opus 5.5 (Anthropic)
Contact:  jeff@westernspark.us
Created on:  12/18/26

Myopic electricity run on the mini model:  checked against perfect foresight, and for what it
writes to the results database.

"""

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from cnems.common.model_sequencer import IterationStatus
from cnems.common.models_modes import ModelType, RunMode
from cnems.common.myopics.myopic_config import MyopicConfig
from cnems.common.myopics.myopic_index import MyopicIndex
from cnems.drivers.standalone_myopic import StandaloneMyopicDriver
from cnems.models.electricity.sequencer import LEDGER_VARIABLES, ElectricitySequencer
from tests.electric.mini_model import MiniModelData, mini_configs, patch_loaders


class ObjectiveRecorder(ElectricitySequencer):
    """An electricity sequencer that keeps each accepted window's objective."""

    def __init__(self) -> None:
        """Start with no objectives recorded."""
        super().__init__()
        self.objectives: list[float] = []

    def write_window(self, mi: MyopicIndex, status: IterationStatus) -> None:
        """Keep the window's objective, then write it as usual."""
        objective = self.get_objective_value()
        assert objective is not None
        self.objectives.append(objective)
        super().write_window(mi, status)


def test_myopic_without_expansion_matches_perfect_foresight(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, mini_data: MiniModelData
) -> None:
    """Without expansion, one-year windows add up to the perfect-foresight objective.

    The objective of this test is to show that a myopic run is wired correctly end to end:  with
    capacity expansion off nothing links the years, so the one-year windows' objectives must sum
    to the full-horizon objective.  It also shows what the run leaves in the results database:
    every core variable the model has, for every year, and an ``objective_results`` row with the
    run's status and no objective.
    """
    patch_loaders(monkeypatch, mini_data)
    common_config, elec_config = mini_configs(tmp_path, mini_data.years)

    perfect = ElectricitySequencer()
    perfect.build_model(common_config, elec_config)
    perfect.solve_model()
    perfect_objective = perfect.get_objective_value()

    myopic_config = common_config.model_copy(
        update={
            'mode': RunMode.STANDALONE_MYOPIC,
            'myopic': MyopicConfig(view=1, step=1),
            'database_path': tmp_path / 'results.sqlite',
        }
    )
    myopic = ObjectiveRecorder()
    StandaloneMyopicDriver.run_model(myopic, ModelType.ELECTRICITY, myopic_config, elec_config)

    assert len(myopic.objectives) == len(mini_data.years)
    assert sum(myopic.objectives) == pytest.approx(perfect_objective, rel=1e-9)

    with closing(sqlite3.connect(myopic_config.database_path)) as conn:
        for name in LEDGER_VARIABLES:
            var = perfect.model.component(name)
            if var is None or len(var) == 0:
                continue
            years = {year for (year,) in conn.execute(f'SELECT DISTINCT year FROM {name}')}
            assert years == set(mini_data.years), name
        assert conn.execute('SELECT * FROM objective_results').fetchall() == [
            ('mini_model', 'electricity', 'BEST', None)
        ]


def run_myopic_planned_gas(
    monkeypatch: pytest.MonkeyPatch,
    root: Path,
    data: MiniModelData,
    *,
    existing: list[float],
    load: list[float],
    view: int,
    step: int,
) -> dict[str, list[float]]:
    """Run 2030-2033 myopically with Gas buildable and retirable, planned per ``existing``.

    Parameters
    ----------
    monkeypatch : pytest.MonkeyPatch
    root : Path
        Scratch directory for the configs and the results database.
    data : MiniModelData
        The bare mini model data; extended here to four years.
    existing, load : list[float]
        R1's existing Gas MW, and its load in MW (flat over the hours), by year.
    view, step : int
        The myopic settings.

    Returns
    -------
    dict[str, list[float]]
        R1's Gas MW by year, for ``capacity_builds``, ``capacity_retirements`` and
        ``capacity_total``.
    """
    data.years = [2030, 2031, 2032, 2033]
    data.set_buildable('Gas', 1)
    data.set_retirable('Gas', 1)
    data.add_capacity('Gas', 100.0)
    data.add_operating_costs('Gas', generation_cost=30.0, fom_cost=10.0)
    data.add_rows(
        'capital_cost', {(r, 'Gas', 1, y): 1000.0 for r, y in data.every('region', 'year')}
    )
    data.set_load('R2', dict.fromkeys(data.hours, 80.0))
    for year, mw, demand in zip(data.years, existing, load, strict=True):
        data.add_capacity('Gas', mw, regions=['R1'], years=[year])
        data.set_load('R1', dict.fromkeys(data.hours, demand), years=[year])
    patch_loaders(monkeypatch, data)
    common_config, elec_config = mini_configs(root, data.years, capacity_expansion=True)
    myopic_config = common_config.model_copy(
        update={
            'mode': RunMode.STANDALONE_MYOPIC,
            'myopic': MyopicConfig(view=view, step=step),
            'database_path': root / 'results.sqlite',
        }
    )
    StandaloneMyopicDriver.run_model(
        ElectricitySequencer(), ModelType.ELECTRICITY, myopic_config, elec_config
    )
    results = {}
    with closing(sqlite3.connect(myopic_config.database_path)) as conn:
        for name in ('capacity_builds', 'capacity_retirements', 'capacity_total'):
            rows = conn.execute(
                f"SELECT {name} FROM {name} WHERE region = 'R1' AND tech = 'Gas' ORDER BY year"
            )
            results[name] = [mw for (mw,) in rows]
    return results


# one-year windows, overlapping windows, back-to-back two-year windows, and a single window over
# the whole run (perfect foresight)
@pytest.mark.parametrize(('view', 'step'), [(1, 1), (2, 1), (2, 2), (4, 4)])
def test_planned_retirement_is_not_retired_early(
    view: int,
    step: int,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    mini_data: MiniModelData,
) -> None:
    """Capacity planned to retire stays until its date, and its replacement is built once.

    The objective of this test is to show that the model leaves capacity with a planned retirement
    alone, whether or not the window sees the planned date.  R1 has no load in 2030, so its 100 MW
    would be retired to save FOM were it not planned to retire in 2031.  The 80 MW needed from then
    on is built in 2031 and carries to every later year.
    """
    res = run_myopic_planned_gas(
        monkeypatch,
        tmp_path,
        mini_data,
        existing=[100.0, 0.0, 0.0, 0.0],
        load=[0.0, 80.0, 80.0, 80.0],
        view=view,
        step=step,
    )
    assert res['capacity_retirements'] == pytest.approx([0.0, 0.0, 0.0, 0.0], abs=1e-4)
    assert res['capacity_builds'] == pytest.approx([0.0, 80.0, 0.0, 0.0], abs=1e-4)
    assert res['capacity_total'] == pytest.approx([100.0, 80.0, 80.0, 80.0], abs=1e-4)


def test_unplanned_capacity_and_model_builds_can_retire(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, mini_data: MiniModelData
) -> None:
    """The model retires the 70 MW with no planned retirement, and later its own build.

    The objective of this test is to show that only the capacity with a planned retirement is kept
    from retiring.  R1 has no load in 2030, so the model retires all but the 30 MW planned to
    retire in 2031.  It builds 80 MW for the 2031 load, then retires it in 2032 when the load is
    gone.
    """
    res = run_myopic_planned_gas(
        monkeypatch,
        tmp_path,
        mini_data,
        existing=[100.0, 70.0, 70.0, 70.0],
        load=[0.0, 80.0, 0.0, 0.0],
        view=1,
        step=1,
    )
    assert res['capacity_retirements'] == pytest.approx([70.0, 0.0, 80.0, 0.0], abs=1e-4)
    assert res['capacity_builds'] == pytest.approx([0.0, 80.0, 0.0, 0.0], abs=1e-4)
    assert res['capacity_total'] == pytest.approx([30.0, 80.0, 0.0, 0.0], abs=1e-4)
