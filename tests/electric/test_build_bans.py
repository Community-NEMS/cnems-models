"""
Created as part of the C-NEMS Project.

Written by:  Sauleh Siddiqui
Written with:  Claude Opus 5.5 (Anthropic)
Contact:  sauleh@american.edu
Created on:  12/24/26

Regional build bans on the mini model (``tests/electric/mini_model.py``).
"""

import pyomo.environ as pyo
import pytest

from cnems.common.model_sequencer import IterationStatus
from tests.electric.mini_model import MiniModelData, add_solar_expansion


def test_build_ban_removes_builds_only(build_mini, mini_data: MiniModelData) -> None:
    """A banned location loses its builds and keeps its existing capacity; R2 still builds."""
    add_solar_expansion(mini_data)  # Solar buildable in R1 and R2, 50 MW existing in R1
    mini_data.policy['regional_build_ban'][('R1', 'Solar', 1)] = 1.0

    sequencer, model = build_mini(capacity_expansion=True, build_bans=True)

    builds = {key[:3] for key in model.capacity_build_index}
    assert ('R1', 'Solar', 1) not in builds
    assert ('R2', 'Solar', 1) in builds
    assert all(('R1', 'Solar', 1, y) in model.capacity_total for y in mini_data.years)

    _, status = sequencer.solve_model()
    assert status is IterationStatus.BEST
    # R2's day shortfall of 50 MW at CF 0.5 still needs 100 MW of new Solar in 2030
    assert pyo.value(model.capacity_builds['R2', 'Solar', 1, 2030]) == pytest.approx(100.0)
