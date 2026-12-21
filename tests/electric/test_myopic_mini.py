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
from cnems.executors.standalone_myopic import StandaloneMyopicExecutor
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
    StandaloneMyopicExecutor.run_model(myopic, ModelType.ELECTRICITY, myopic_config, elec_config)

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
