"""
Created as part of the C-NEMS Project.

Written by:  J. F. Hyink
Written with:  Claude Opus 5.5 (Anthropic)
Contact:  jeff@westernspark.us
Created on:  12/20/26

Learning in myopic runs:  the curve rebase that carries earlier windows' builds into a window, and
a myopic run on the mini model that prices its later window on that experience.

"""

from pathlib import Path

import pytest
from pyomo.environ import SolverFactory, value

from cnems.common.models_modes import ModelType, RunMode
from cnems.common.myopics.myopic_config import MyopicConfig
from cnems.drivers.standalone_myopic import StandaloneMyopicDriver
from cnems.models.electricity.learning import learning_cost, learning_multiplier
from cnems.models.electricity.param_data import ParamData
from cnems.models.electricity.sequencer import ElectricitySequencer
from tests.electric.mini_model import (
    MiniModelData,
    add_solar_learning,
    mini_configs,
    patch_loaders,
)

C0 = 1000.0
"""initial cost per MW, as in ``add_solar_learning``"""


@pytest.mark.parametrize('later', [0.0, 50.0, 1.0e4])
@pytest.mark.parametrize('prior', [0.5, 100.0, 5.0e3])
@pytest.mark.parametrize('baseline', [100.0, 2500.0])
@pytest.mark.parametrize('rate', [0.0145, 0.322])
def test_rebase_prices_as_if_prior_builds_were_in_the_model(
    later: float, prior: float, baseline: float, rate: float
) -> None:
    """The rebased curve, priced on later experience alone, matches the original curve.

    The objective of this test is to show that rebasing on ``prior`` MW gives every later build the
    cost it would have on the original curve with ``prior + later`` MW of experience, for any
    split of the experience between earlier windows and this one.
    """
    baseline_r, cost_r = ParamData.rebase_learning(
        {('Solar',): baseline},
        {('R1', 'Solar', 1): C0, ('R2', 'Solar', 1): C0},
        {('Solar',): rate},
        {'Solar': prior},
    )
    expected = C0 * learning_multiplier(prior + later, baseline, rate)
    for region in ('R1', 'R2'):
        rebased = learning_cost(
            build_quantity=1.0,
            cumulative_quantity=later,
            baseline_quantity=baseline_r['Solar',],
            initial_cost=cost_r[region, 'Solar', 1],
            learning_rate=rate,
        )
        assert rebased == pytest.approx(expected, rel=1e-12)


def test_rebase_leaves_other_techs_and_rejects_missing_curves() -> None:
    """Only techs with prior builds change, and a tech with builds but no curve is an error.

    The objective of this test is to show that a tech at 0 MW, and one not in the prior builds,
    keep their input values, and that prior builds for a tech without learning data raise an
    error instead of being ignored.
    """
    baseline = {('Solar',): 100.0, ('Wind',): 200.0}
    cost = {('R1', 'Solar', 1): C0, ('R1', 'Wind', 1): 2 * C0}
    rate = {('Solar',): 0.1, ('Wind',): 0.1}

    # zero MW of prior experience is a no-op:  both dicts come back equal to the inputs
    assert ParamData.rebase_learning(baseline, cost, rate, {'Solar': 0.0}) == (baseline, cost)
    new_baseline, new_cost = ParamData.rebase_learning(baseline, cost, rate, {'Solar': 50.0})
    assert new_baseline['Wind',] == 200.0
    assert new_cost['R1', 'Wind', 1] == 2 * C0
    with pytest.raises(ValueError, match='no supply_curve_learning'):
        ParamData.rebase_learning(baseline, cost, rate, {'Gas': 10.0})


@pytest.mark.parametrize('learning', ['linear', 'nonlinear'])
def test_myopic_window_learns_from_earlier_builds(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, mini_data: MiniModelData, learning: str
) -> None:
    """The second one-year window prices Solar on the first window's builds.

    The objective of this test is to show the carry end to end:  the 2030 window's Solar builds,
    read back from the ledger, set the learned unit cost of a 2031 build to the cost on the input
    curve after that much experience, in both learning modes.
    """
    if learning == 'nonlinear' and not SolverFactory('ipopt').available(exception_flag=False):
        pytest.skip('nonlinear learning requires ipopt, which is not in this environment')
    add_solar_learning(mini_data)
    patch_loaders(monkeypatch, mini_data)
    common_config, elec_config = mini_configs(
        tmp_path, mini_data.years, capacity_expansion=True, expansion_learning_type=learning
    )
    common_config = common_config.model_copy(
        update={
            'mode': RunMode.STANDALONE_MYOPIC,
            'myopic': MyopicConfig(view=1, step=1),
            'database_path': tmp_path / 'results.sqlite',
        }
    )
    sequencer = ElectricitySequencer()
    solved = StandaloneMyopicDriver.run_model(
        sequencer, ModelType.ELECTRICITY, common_config, elec_config
    )

    last = solved[-1]
    prior = sequencer.prior_learning_builds(last).get('Solar', 0.0)
    assert prior > 0, 'expected the first window to build Solar'
    expected = C0 * learning_multiplier(prior, 100.0, 0.1)

    model = sequencer.model
    year = last.base_year
    for region in ('R1', 'R2'):
        if learning == 'linear':
            unit_cost = value(model.capital_cost[region, 'Solar', 1, year])
        else:
            unit_cost = value(
                learning_cost(
                    build_quantity=1.0,
                    cumulative_quantity=0.0,  # the window holds no year before its own
                    baseline_quantity=model.supply_curve_learning['Solar'],
                    initial_cost=model.capital_cost_initial[region, 'Solar', 1],
                    learning_rate=model.learning_rate['Solar'],
                )
            )
        assert unit_cost == pytest.approx(expected, rel=1e-9), region
