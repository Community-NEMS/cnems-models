"""
Created as part of the C-NEMS Project.

Written by:  J. F. Hyink
Written with:  Claude Opus 5.5 (Anthropic)
Contact:  jeff@westernspark.us
Created on:  12/21/26

The natural gas model in standalone myopic mode.  Nothing links one year to the next in the
model, so every myopic run must reproduce the perfect-foresight run year for year.

"""

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from cnems.common.common_config import CommonConfig
from cnems.common.database.table_names import NG_TABLE_NAME
from cnems.common.model_sequencer import IterationStatus
from cnems.common.models_modes import ModelType, RunMode
from cnems.common.myopics.myopic_config import MyopicConfig
from cnems.common.myopics.myopic_index import MyopicIndex
from cnems.definitions import PROJECT_ROOT
from cnems.drivers.standalone_myopic import StandaloneMyopicDriver
from cnems.models.natural_gas.data import load_all
from cnems.models.natural_gas.ng_config import NGConfig
from cnems.models.natural_gas.sequencer import NGSequencer

# TODO:  Look for ways to minimize/remove dependence on the "shipped" data.
#        Perhaps make a NG "mini model" as we have done for electricity side.
CONFIG_PATH = Path(PROJECT_ROOT, 'tests/natural_gas/basic_ng_config.toml')


class ObjectiveRecorder(NGSequencer):
    """An NG sequencer that keeps each accepted window's objective."""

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


@pytest.fixture(scope='module')
def configs() -> tuple[CommonConfig, NGConfig]:
    """The basic NG config pair (all regions, 2025-2050 every five years)."""
    common_config, remainder = CommonConfig.from_toml(CONFIG_PATH)
    return common_config, NGConfig(**remainder.pop('natural_gas'))


@pytest.fixture(scope='module')
def perfect(configs: tuple[CommonConfig, NGConfig]) -> NGSequencer:
    """A solved perfect-foresight run over every summary year."""
    sequencer = NGSequencer()
    sequencer.build_model(*configs)
    sequencer.solve_model()
    return sequencer


def run_myopic(
    configs: tuple[CommonConfig, NGConfig], tmp_path: Path, view: int, step: int
) -> tuple[ObjectiveRecorder, CommonConfig]:
    """Run the NG model myopically with ``view`` / ``step``, its database in ``tmp_path``.

    Returns
    -------
    tuple[ObjectiveRecorder, CommonConfig]
        The sequencer after the run, and the myopic config it ran under.
    """
    common_config, ng_config = configs
    myopic_config = common_config.model_copy(
        update={
            'mode': RunMode.STANDALONE_MYOPIC,
            'myopic': MyopicConfig(view=view, step=step),
            'database_path': tmp_path / 'results.sqlite',
            'output_path': tmp_path / 'output',
        }
    )
    sequencer = ObjectiveRecorder()
    StandaloneMyopicDriver.run_model(sequencer, ModelType.NATURAL_GAS, myopic_config, ng_config)
    return sequencer, myopic_config


def read_table(db_path: Path, name: str) -> dict[tuple, float]:
    """Read one NG results table as ``{(index...): value}``."""
    with closing(sqlite3.connect(db_path)) as conn:
        cursor = conn.execute(f'SELECT * FROM {NG_TABLE_NAME[name]}')
        return {tuple(row[1:-1]): row[-1] for row in cursor}


@pytest.mark.parametrize(('view', 'step'), [(1, 1), (2, 1), (3, 2)])
def test_myopic_matches_perfect_foresight(
    configs: tuple[CommonConfig, NGConfig],
    perfect: NGSequencer,
    tmp_path: Path,
    view: int,
    step: int,
) -> None:
    """Every region-year's price and production match the perfect-foresight run.

    The objective of this test is to show that NG myopic windows, overlapping or not, leave in the
    database the same results a single full-horizon solve gives, since the model has no
    year-to-year link to break.
    """
    _, myopic_config = run_myopic(configs, tmp_path, view, step)
    db_path = myopic_config.database_path

    prices = read_table(db_path, 'gas_price')
    expected_prices = {(gi.region, gi.year): p for gi, p in perfect.model.poll_gas_price().items()}
    assert prices.keys() == expected_prices.keys()
    for key, price in expected_prices.items():
        assert prices[key] == pytest.approx(price, rel=1e-5, abs=1e-6), key

    production = read_table(db_path, 'production_total')
    model = perfect.model
    assert len(production) == len(model.production_total)
    for (region, year), expression in model.production_total.items():
        assert production[region, year] == pytest.approx(expression(), rel=1e-6), (region, year)


def test_load_all_takes_window_years(configs: tuple[CommonConfig, NGConfig]) -> None:
    """``load_all(years=...)`` loads only those years, with the full run's demand for them."""
    common_config, ng_config = configs
    window = load_all(ng_config=ng_config, common_config=common_config, years=[2030])
    full = load_all(ng_config=ng_config, common_config=common_config)

    assert window['years'] == [2030]
    assert {year for (_, _, year) in window['demand']} == {2030}
    assert window['demand'] == {key: v for key, v in full['demand'].items() if key[2] == 2030}
