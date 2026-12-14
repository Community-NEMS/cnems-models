"""Regression tests for cumulative Q0 expansion, its supply integral and period accounting.

Created as part of the C-NEMS Project.
Written with:  GPT-6 (OpenAI)
Created on:  12/7/26
"""

from pathlib import Path

import pytest
from pydantic import ValidationError
from pyomo.environ import value

from cnems.common.common_config import CommonConfig
from cnems.common.iterative_sequencer import IterativeSequencer
from cnems.common.model_sequencer import IterationStatus
from cnems.definitions import PROJECT_ROOT
from cnems.models.natural_gas.constants import UNSERVED_DEMAND_PENALTY
from cnems.models.natural_gas.data_validation import validate_supply_anchors
from cnems.models.natural_gas.ng_config import NGConfig
from cnems.models.natural_gas.postprocessor import _extract_expansion, _extract_prices
from cnems.models.natural_gas.sequencer import NGSequencer

REGION = 'east_south_central'  # No international trade or domestic arcs when run alone.


@pytest.fixture
def configs() -> tuple[CommonConfig, NGConfig]:
    """Two representative years covering 2023–2030, with a single domestic producer."""
    common, sections = CommonConfig.from_toml(PROJECT_ROOT / 'run_configs/qshift_ng_config.toml')
    common.summary_years = [2025, 2030]
    config = NGConfig(**sections['natural_gas'], region_filter=[REGION])
    return common, config


@pytest.mark.parametrize('rate', [0, 0.05])
def test_shift_equals_reanchored_supply_plus_capacity_payments(
    configs: tuple[CommonConfig, NGConfig], rate: float
) -> None:
    """Fixed additions reproduce an independently reanchored QP plus discounted annual charges."""
    common, cfg = configs
    common.accounting.discount_rate = rate
    seq = NGSequencer()
    m = seq.build_model(common, cfg)
    fixed = NGSequencer()
    ref = fixed.build_model(
        common,
        cfg.model_copy(update={'capacity_formulation': 'fixed_q0', 'discount_fixed_q0': True}),
    )
    builds = {2025: 140.0, 2030: 25.0}
    stock = 0.0
    expected_cost = 0.0
    first = common.discount_base_year
    for y, build in builds.items():
        stock += build
        m.capacity_expansion[REGION, y].fix(build)
        ref.update_supply_capacity({(REGION, 'hsm', y): value(m.q0[REGION, y]) + stock})
        block_weight = sum(
            (1 + rate) ** -(j - common.discount_base_year + 1) for j in range(first, y + 1)
        )
        assert value(m.year_cost_weight[y]) == pytest.approx(block_weight)
        expected_cost += stock * value(m.bcf_to_mmbtu) * cfg.qshift_cost_per_mmbtu * block_weight
        first = y + 1

    assert IterativeSequencer.solve_iteration(seq).status is IterationStatus.USABLE
    assert (
        IterativeSequencer.solve_iteration(fixed, solver_name='highs').status
        is IterationStatus.USABLE
    )
    assert value(m.total_cost) - value(ref.total_cost) == pytest.approx(expected_cost, rel=1e-6)
    assert value(m.expansion_cost) == pytest.approx(expected_cost)
    assert m.poll_gas_price() == pytest.approx(ref.poll_gas_price(), abs=1e-5)
    assert _extract_prices(m).gas_price_per_mmbtu.tolist() == pytest.approx(
        list(ref.poll_gas_price().values()), abs=1e-5
    )
    report = _extract_expansion(m)
    assert report.in_service_bcf_per_year.tolist() == pytest.approx([140, 165])
    assert report.pv_capacity_cost_usd.sum() == pytest.approx(expected_cost)
    for key in m.q_base:
        assert value(m.q_base[key]) == pytest.approx(value(ref.q_base[key]))
        assert value(m.p_base[key]) == value(ref.p_base[key])
    for (r, t, y), cost in m.supply_step_cost.items():
        k = int(t.removeprefix('step'))
        q = value(m.sstep[r, t, y])
        width = value(ref.q_base[r, k + 1, y] - ref.q_base[r, k, y])
        p = value(ref.p_base[r, k, y])
        dp = value(ref.p_base[r, k + 1, y]) - p
        assert value(cost) == pytest.approx(
            (p * q + 0.5 * dp * q**2 / width) * value(m.bcf_to_mmbtu), abs=0.1
        )


@pytest.mark.parametrize('demand_year', [2025, 2030])
def test_build_from_zero_when_needed_and_keep_capacity(
    configs: tuple[CommonConfig, NGConfig], demand_year: int
) -> None:
    """A greenfield region builds in time for a demand pulse, then keeps its enlarged floor."""
    seq = NGSequencer()
    m = seq.build_model(*configs)
    m.update_supply_capacity({(REGION, 'hsm', y): 0.0 for y in m.year})
    for (_, sector, y), demand in m.demand.items():
        demand.set_value(100.0 if sector == 'industrial' and y == demand_year else 0.0)

    assert IterativeSequencer.solve_iteration(seq).status is IterationStatus.USABLE
    build = value(m.capacity_expansion[REGION, demand_year])
    assert build > 1
    for y in m.year:
        stock = build if y >= demand_year else 0.0
        assert value(m.effective_q0[REGION, y]) == pytest.approx(stock, abs=1e-5)
        assert value(m.q_min[REGION, y]) == pytest.approx(
            stock * m.qp_scalars['supply_curve_qmin_fraction'], abs=1e-5
        )
        if y != demand_year:
            assert value(m.production_total[REGION, y]) == pytest.approx(
                value(m.q_min[REGION, y]), abs=1e-5
            )


@pytest.mark.parametrize('cost', [-1, float('nan'), float('inf')])
def test_invalid_expansion_cost(cost: float) -> None:
    """Expansion prices must be finite and nonnegative."""
    with pytest.raises(ValidationError, match='qshift_cost_per_mmbtu'):
        NGConfig(input_path=Path('input/natural_gas'), qshift_cost_per_mmbtu=cost)


def test_expensive_build_can_be_declined(configs: tuple[CommonConfig, NGConfig]) -> None:
    """When the annual payment exceeds the shortage penalty, a zero-base region stays short."""
    common, cfg = configs
    seq = NGSequencer()
    m = seq.build_model(common, cfg.model_copy(update={'qshift_cost_per_mmbtu': 10_000.0}))
    m.update_supply_capacity({(REGION, 'hsm', y): 0.0 for y in m.year})
    assert IterativeSequencer.solve_iteration(seq).status is IterationStatus.PENALTY
    for y in m.year:
        assert value(m.expansion_in_service[REGION, y]) == pytest.approx(0.0, abs=1e-6)
        assert m.poll_gas_price()[REGION, y] == pytest.approx(UNSERVED_DEMAND_PENALTY)


def test_greenfield_price_anchor_must_be_usable() -> None:
    """A zero base anchor may become productive during a Qshift solve."""
    assert not validate_supply_anchors(
        {REGION: [(0.0, 2.0)]}, {(REGION, 2025): (1.0, 0.0)}, [REGION], [2025], qshift_enabled=True
    )
