"""Verify the isolated Golombek curve, commissioning lag and annual payments.

Created as part of the C-NEMS Project.
Written by:  Codex
Written with:  GPT-6 (OpenAI)
Contact:  C-NEMS maintainers (see .github/CODEOWNERS)
Created on:  12/7/26
"""

from math import log1p

import pytest
from pydantic import ValidationError
from pyomo.environ import value

from cnems.common.common_config import parse_config_file
from cnems.definitions import PROJECT_ROOT
from cnems.models.natural_gas.data import load_all
from cnems.models.natural_gas.ng_model_golombek import (
    GolombekNGModel,
    GolombekSettings,
    build_model,
    regional_results,
    solve_model,
)

REGION = 'east_south_central'  # No international trade; no domestic arcs when isolated.


@pytest.fixture
def inputs():
    """A single producer with three unequally weighted periods."""
    common, sections = parse_config_file(PROJECT_ROOT / 'run_configs/golombek_ng_config.toml')
    common.summary_years = [2025, 2030, 2035]
    settings = GolombekSettings.model_validate(sections['golombek'])
    settings.inputs.region_filter = [REGION]
    data = load_all(common_config=common, ng_config=settings.inputs)
    return common, settings, data


def test_cost_and_derivatives_match_paper(inputs):
    """Compare cost, marginal output cost and capacity benefit to equations (3a–c)."""
    common, settings, data = inputs
    m = GolombekNGModel(data, common, settings)
    key = REGION, 2030
    initial = value(m.base_capacity[REGION])
    alpha, beta, gamma = (value(p[key]) for p in (m.alpha, m.beta, m.gamma))
    conversion = value(m.bcf_to_mmbtu)

    def evaluate(q, capacity):
        m.production_total[key].set_value(q)
        m.expansion_in_service[key].set_value(capacity - initial)
        m.spare_fraction[key].set_value(1 - q / capacity)
        assert abs(value(m.production_capacity[key].body)) < 1e-8
        return value(m.annual_production_cost[key]) / conversion

    capacity = 1.5 * initial
    for utilization in (0.0, 0.5, 0.9, 0.9999):
        q = utilization * capacity
        actual = evaluate(q, capacity)
        log_spare = log1p(-utilization)
        expected = (alpha + gamma) * q + beta * q**2 + gamma * (capacity - q) * log_spare
        mc = alpha + 2 * beta * q - gamma * log_spare
        assert actual == pytest.approx(expected)
        assert value(m.marginal_production_cost[key]) == pytest.approx(mc)
        if q:
            h = capacity * 1e-7
            dq = (evaluate(q + h, capacity) - evaluate(q - h, capacity)) / (2 * h)
            dk = (evaluate(q, capacity + h) - evaluate(q, capacity - h)) / (2 * h)
            assert dq == pytest.approx(mc, rel=1e-6)
            assert dk == pytest.approx(gamma * (log_spare + utilization), rel=1e-6)
    evaluate(value(m.reference_production[REGION]), initial)
    assert value(m.marginal_production_cost[key]) == pytest.approx(value(m.reference_price[key]))


def test_greenfield_optimum_and_discounted_payments(inputs):
    """The analytic capacity optimum supplies a pulse, then pays for retained idle capacity."""
    common, settings, data = inputs
    data['supply_cost_tiers'][REGION] = [(0.0, 3.0)]
    data['supply_anchors'] = {}
    years = common.summary_years
    start = common.discount_base_year
    weights = {}
    for y in years:
        weights[y] = sum(
            (1 + common.accounting.discount_rate) ** -(j - common.discount_base_year + 1)
            for j in range(start, y + 1)
        )
        start = y + 1
    target_u, target_q = 0.75, 100.0
    gamma = (
        3.0
        * (1 - settings.intercept_share - settings.quadratic_marginal_share)
        / -log1p(-settings.reference_utilization)
    )
    # Present value of marginal cost relief in 2030 equals two periods of payments.
    price = gamma * (-log1p(-target_u) - target_u) * weights[2030] / (weights[2030] + weights[2035])
    m = GolombekNGModel(
        data, common, settings.model_copy(update={'capacity_cost_per_mmbtu': price})
    )
    delivered = (
        target_q * (1 - value(m.intrastate_loss[REGION])) / (1 + value(m.plant_fuel_frac[REGION]))
    )
    for (_, sector, year), demand in m.demand.items():
        demand.set_value(delivered if year == 2030 and sector == 'industrial' else 0)
    assert solve_model(m) == 'USABLE'
    k = target_q / target_u
    assert value(m.capacity_expansion[REGION, 2025]) == pytest.approx(k, abs=1e-4)
    assert value(m.capacity_expansion[REGION, 2030]) == pytest.approx(0, abs=1e-5)
    assert m.capacity_expansion[REGION, 2035].bounds == (0, 0)
    frame = regional_results(m)
    assert frame.base_capacity_bcf_per_year.tolist() == [0, 0, 0]
    assert frame.production_bcf_per_year.tolist() == pytest.approx([0, target_q, 0], abs=1e-5)
    assert frame.added_capacity_in_service_bcf_per_year.tolist() == pytest.approx(
        [0, k, k], abs=1e-4
    )
    payment = k * price * value(m.bcf_to_mmbtu)
    assert frame.annual_capacity_payment_usd.tolist() == pytest.approx([0, payment, payment])
    pv_capital = payment * (weights[2030] + weights[2035])
    assert value(m.expansion_cost) == pytest.approx(pv_capital)
    assert frame.pv_capacity_payment_usd.sum() == pytest.approx(pv_capital)
    gather = target_q * value(m.gathering_charge[REGION]) * value(m.bcf_to_mmbtu) * weights[2030]
    assert value(m.total_cost) == pytest.approx(
        frame.pv_production_cost_usd.sum() + pv_capital + gather
    )
    expected_hub_price = (
        value(m.marginal_production_cost[REGION, 2030]) + value(m.gathering_charge[REGION])
    ) / (1 - value(m.intrastate_loss[REGION]))
    assert m.poll_gas_price()[REGION, 2030] == pytest.approx(expected_hub_price, rel=1e-6)


def test_no_same_period_supply_from_zero(inputs):
    """First-period demand in a greenfield market can only use the market shortfall backstop."""
    common, settings, data = inputs
    data['supply_cost_tiers'][REGION] = [(0.0, 3.0)]
    data['years'] = common.summary_years = [2025]
    m = GolombekNGModel(data, common, settings)
    assert solve_model(m) == 'PENALTY'
    assert value(m.production_total[REGION, 2025]) == pytest.approx(0, abs=1e-8)
    assert value(m.annual_production_cost[REGION, 2025]) == pytest.approx(0, abs=1e-5)
    assert value(m.annual_expansion_cost[REGION, 2025]) == 0


@pytest.mark.parametrize(('price', 'builds_expected'), [(1.00, False), (0.10, True)])
def test_regional_investments_satisfy_paper_marginal_condition(price, builds_expected):
    """Check every vintage against independently calculated discounted marginal costs."""
    common, sections = parse_config_file(PROJECT_ROOT / 'run_configs/golombek_ng_config.toml')
    settings = GolombekSettings.model_validate(
        sections['golombek'] | {'capacity_cost_per_mmbtu': price}
    )
    m = build_model(common, settings)
    assert solve_model(m) == 'USABLE'
    built = []
    for region in m.region_analyze:
        expected_stock = 0.0
        for i, y in enumerate(common.summary_years):
            assert value(m.expansion_in_service[region, y]) == pytest.approx(
                expected_stock, abs=1e-5
            )
            addition = value(m.capacity_expansion[region, y])
            expected_stock += addition
            # An extra unit earns operating savings and pays the charge in every later period.
            gradient = 0.0
            for future in common.summary_years[i + 1 :]:
                u = value(m.production_total[region, future]) / value(
                    m.available_capacity[region, future]
                )
                assert 0 <= u < 1
                derivative = value(m.gamma[region, future]) * (log1p(-u) + u)
                gradient += value(m.year_cost_weight[future]) * (derivative + price)
            assert gradient >= -1e-6
            if addition > 1e-4:
                assert gradient == pytest.approx(0, abs=1e-6)
                built.append(addition)
    assert bool(built) == builds_expected


@pytest.mark.parametrize(
    'override',
    [
        {'capacity_cost_per_mmbtu': 0},
        {'reference_utilization': 1},
        {'reference_utilization': 0},
        {'quadratic_marginal_share': 0.5},
        {'intercept_share': float('nan')},
        {'greenfield_reference_bcf_per_year': 0},
    ],
)
def test_trial_requires_a_finite_economic_curve(inputs, override):
    """Reject singular calibration or free unbounded capacity before solving."""
    _, settings, _ = inputs
    with pytest.raises(ValidationError):
        GolombekSettings.model_validate(settings.model_dump() | override)
