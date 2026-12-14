"""Check fixed-Q0 expansion dispatch, cumulative investment and discounted cash flows.

Created as part of the C-NEMS Project.
Written by:  Codex
Written with:  GPT-6 (OpenAI)
Contact:  C-NEMS maintainers (see .github/CODEOWNERS)
Created on:  12/7/26
"""

import pytest
from pydantic import ValidationError
from pyomo.environ import Constraint, value

from cnems.common.common_config import CommonConfig
from cnems.common.iterative_sequencer import IterativeSequencer
from cnems.common.model_sequencer import IterationStatus
from cnems.definitions import PROJECT_ROOT
from cnems.models.natural_gas.ng_config import LinearExpansionConfig, NGConfig
from cnems.models.natural_gas.ng_model import NGModel
from cnems.models.natural_gas.postprocessor import (
    _extract_balance,
    _extract_expansion,
    _extract_production,
)
from cnems.models.natural_gas.sequencer import NGSequencer

REGION = 'east_south_central'  # No LNG or cross-border trade in this one-region market.


@pytest.fixture
def configs() -> tuple[CommonConfig, NGConfig]:
    """Use two unequal representative periods and the standalone linear-expansion input."""
    common, sections = CommonConfig.from_toml(
        PROJECT_ROOT / 'run_configs/linear_expansion_ng_config.toml'
    )
    common.summary_years = [2025, 2030]
    return common, NGConfig(**sections['natural_gas'], region_filter=[REGION])


def _set_market(model: NGModel, base: float, demand_by_year: dict[int, float]) -> None:
    """Give the region a known base Q0 and only industrial demand."""
    model.update_supply_capacity({(REGION, 'hsm', y): base for y in model.year})
    model.demand.store_values(
        {
            (r, sector, y): demand_by_year[y] if sector == 'industrial' else 0.0
            for r, sector, y in model.demand
        }
    )


@pytest.mark.parametrize('solver', ['highs', 'ipopt'])
def test_linear_build_dispatch_and_payments(
    configs: tuple[CommonConfig, NGConfig], solver: str
) -> None:
    """Build from zero for an early demand pulse, then retain and pay for idle capacity."""
    common, config = configs
    seq = NGSequencer()
    model = seq.build_model(common, config)
    _set_market(model, base=0, demand_by_year={2025: 100, 2030: 0})
    assert (
        IterativeSequencer.solve_iteration(seq, solver_name=solver).status is IterationStatus.USABLE
    )
    output = (
        100
        * (1 + value(model.plant_fuel_frac[REGION]))
        / (1 - value(model.intrastate_loss[REGION]))
    )
    for y in model.year:
        assert value(model.effective_q0[REGION, y]) == 0
        assert value(model.q_min[REGION, y]) == 0
        assert value(model.expansion_in_service[REGION, y]) == pytest.approx(output, abs=1e-5)
        expected = output if y == 2025 else 0.0
        assert value(model.capacity_expansion[REGION, y]) == pytest.approx(expected, abs=1e-5)
        assert value(model.expansion_production[REGION, y]) == pytest.approx(expected, abs=1e-5)

    rate = common.accounting.discount_rate
    first = common.discount_base_year
    first_weight = sum((1 + rate) ** -(y - first + 1) for y in range(first, 2026))
    all_weights = sum((1 + rate) ** -(y - first + 1) for y in range(first, 2031))
    energy = output * value(model.bcf_to_mmbtu)
    capital = energy * config.linear_expansion.capacity_cost_per_mmbtu * all_weights
    operating = energy * config.linear_expansion.operating_cost_per_mmbtu * first_weight
    gathering = energy * value(model.gathering_charge[REGION]) * first_weight
    assert value(model.total_cost) == pytest.approx(capital + operating + gathering, rel=1e-6)
    report = _extract_expansion(model)
    assert report.pv_capacity_cost_usd.sum() == pytest.approx(capital)
    assert report.pv_expansion_operating_cost_usd.sum() == pytest.approx(operating)
    assert report.expansion_production_bcf_per_year.tolist() == pytest.approx([output, 0], abs=1e-5)
    production = _extract_production(model).groupby('year').production_bcf.sum()
    assert production.tolist() == pytest.approx([output, 0], abs=1e-5)
    assert _extract_balance(model).production_bcf.tolist() == pytest.approx(production.tolist())


def test_stock_leaves_existing_supply_curve_fixed(configs: tuple[CommonConfig, NGConfig]) -> None:
    """An idle block preserves native widths, marginal costs, dispatch and prices."""
    common, config = configs
    config.linear_expansion.operating_cost_per_mmbtu = 100
    seq, baseline = NGSequencer(), NGSequencer()
    model = seq.build_model(common, config)
    ref = baseline.build_model(
        common,
        config.model_copy(update={'capacity_formulation': 'fixed_q0', 'discount_fixed_q0': True}),
    )
    for gas_model in (model, ref):
        _set_market(gas_model, base=100, demand_by_year={2025: 90, 2030: 95})
    model.capacity_expansion[REGION, 2025].fix(60)
    model.capacity_expansion[REGION, 2030].fix(10)
    assert model.total_cost.expr.polynomial_degree() == 2
    assert all(
        c.body.polynomial_degree() <= 1
        for c in model.component_data_objects(Constraint, active=True)
    )
    assert (
        IterativeSequencer.solve_iteration(seq, solver_name='highs').status
        is IterationStatus.USABLE
    )
    assert (
        IterativeSequencer.solve_iteration(baseline, solver_name='highs').status
        is IterationStatus.USABLE
    )
    for key in model.q_base:
        assert value(model.q_base[key]) == value(ref.q_base[key])
    for key in model.sstep:
        assert value(model.supply_step_cost[key]) == pytest.approx(
            value(ref.supply_step_cost[key]), abs=0.10
        )
    assert model.poll_gas_price() == pytest.approx(ref.poll_gas_price(), abs=1e-5)
    assert value(model.total_cost) == pytest.approx(
        value(ref.total_cost) + value(model.expansion_cost)
    )


def test_expansion_configs_are_exclusive(configs: tuple[CommonConfig, NGConfig]) -> None:
    """A run specifies one representation of capacity additions."""
    _, config = configs
    with pytest.raises(ValidationError, match='either linear_expansion or qshift'):
        NGConfig(
            **(config.model_dump() | {'capacity_formulation': None, 'qshift_cost_per_mmbtu': 1.0})
        )


@pytest.mark.parametrize('field', ['capacity_cost_per_mmbtu', 'operating_cost_per_mmbtu'])
@pytest.mark.parametrize('bad', [float('nan'), float('inf'), -1])
def test_invalid_linear_prices(field: str, bad: float) -> None:
    """Both parts of the expansion offer require finite, nonnegative prices."""
    rates = {'capacity_cost_per_mmbtu': 1.0, 'operating_cost_per_mmbtu': 3.0}
    with pytest.raises(ValidationError, match=field):
        LinearExpansionConfig(**(rates | {field: bad}))
