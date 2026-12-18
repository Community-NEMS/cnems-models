"""
Created as part of the C-NEMS Project.

Written by:  J. F. Hyink
Written with:  Claude Opus 5.5 (Anthropic)
Contact:  jeff@westernspark.us
Created on:  12/11/26

Smoke test of the standalone myopic run mode on the shipped data:  every window builds and
solves, and the ledger ends holding every analysis year.

"""

import io
import tomllib
from pathlib import Path

import pytest

from cnems.common.common_config import CommonConfig
from cnems.common.models_modes import ModelType
from cnems.common.myopics.myopic_index import MyopicIndexer
from cnems.common.myopics.myopic_status import MyopicStatusViewer
from cnems.definitions import PROJECT_ROOT
from cnems.executors.standalone_myopic import StandaloneMyopicExecutor
from cnems.models.electricity.elec_config import ElecConfig
from cnems.models.electricity.sequencer import ElectricitySequencer

SUMMARY_YEARS = [2025, 2030, 2035, 2040, 2045, 2050]


def myopic_configs(view: int, step: int, db_path: Path) -> tuple[CommonConfig, ElecConfig]:
    """Build a myopic, capacity-expansion config pair from ``basic_elec_config.toml``.

    Parameters
    ----------
    view, step : int
        The ``[common.myopic]`` settings.
    db_path : Path
        The results database, kept per test since parallel tests share a scenario name.

    Returns
    -------
    tuple[CommonConfig, ElecConfig]
        Regions 7-9, every five years from 2025 (aggregated from 2023).
    """
    with open(Path(PROJECT_ROOT, 'tests/electric/basic_elec_config.toml'), 'rb') as f:
        data = tomllib.load(f)
    common = data['common'] | {
        'mode': 'standalone myopic',
        'summary_years': SUMMARY_YEARS,
        'aggregate_start_year': 2023,
        'myopic': {'view': view, 'step': step},
        'database_path': db_path,
    }
    elec = data['elec_config'] | {'capacity_expansion': True}
    return CommonConfig(**common), ElecConfig(**elec)


@pytest.mark.parametrize(('view', 'step'), [(1, 1), (2, 1), (3, 2)])
def test_myopic_smoke(view: int, step: int, tmp_path: Path) -> None:
    """Every window solves without reversion and is shown once; the ledger ends full.

    The viewer shows one LOAD/SOLV/RCRD row per window, and a UPDT row for every window after the
    first; the ledger ends holding every analysis year.
    """
    common_config, elec_config = myopic_configs(view, step, tmp_path / 'cnems.sqlite')
    sequencer = ElectricitySequencer()
    sequencer.check_myopic_config(elec_config)
    out = io.StringIO()
    viewer = MyopicStatusViewer(SUMMARY_YEARS, stream=out)

    solved = StandaloneMyopicExecutor.run_model(
        sequencer, ModelType.ELECTRICITY, common_config, elec_config, viewer=viewer
    )

    assert solved == list(MyopicIndexer(SUMMARY_YEARS, myopic_view=view, myopic_step=step))
    recorded = {year for (year,) in sequencer.ledger.read('capacity_builds', ('year',))}
    assert recorded == set(SUMMARY_YEARS)
    rows = out.getvalue().splitlines()
    for code in ('LOAD', 'SOLV', 'RCRD'):
        assert sum(row.split()[1] == code for row in rows) == len(solved), code
    # every window after the first carries the earlier windows' decisions
    assert sum(row.split()[1] == 'UPDT' for row in rows) == len(solved) - 1


def test_myopic_capacity_carry(tmp_path: Path) -> None:
    """The last window's ``available_capacity`` is raised by the earlier windows' net builds."""
    common_config, elec_config = myopic_configs(view=2, step=1, db_path=tmp_path / 'cnems.sqlite')
    sequencer = ElectricitySequencer()
    solved = StandaloneMyopicExecutor.run_model(
        sequencer, ModelType.ELECTRICITY, common_config, elec_config
    )

    last = solved[-1]
    carry = sequencer.carried_capacity(last)
    assert carry, 'expected the earlier windows to build or retire something'

    _, plain = sequencer.load_data(
        common_config, elec_config, window_years=last.included_analysis_years
    )
    carried = sequencer.load_window(common_config, elec_config, last)
    before = plain.existing_capacity()
    after = carried.existing_capacity()
    for (region, tech, step), mw in carry.items():
        for year in last.included_analysis_years:
            key = (region, tech, step, year)
            expected = max(before.get(key, 0.0) + mw, 0.0)
            assert after.get(key, 0.0) == pytest.approx(expected), key
