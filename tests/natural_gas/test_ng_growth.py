"""Check capacity units, investment timing and reporting in the gas growth comparison.

Created as part of the C-NEMS Project.
Written by:  Codex
Written with:  GPT-6 (OpenAI)
Contact:  C-NEMS maintainers (see .github/CODEOWNERS)
Created on:  12/14/26
"""

from pathlib import Path

import pandas as pd
import pytest
from pyomo.environ import value

from cnems.definitions import PROJECT_ROOT
from cnems.models.natural_gas.data import load_base_demand
from cnems.models.natural_gas.ng_model import NGModel
from cnems.models.natural_gas.sequencer import NGSequencer
from cnems.tools.analysis import benchmark_ng_growth as growth


@pytest.mark.parametrize('override', [None, 0.37])
def test_matching_capacity_charges(override: float | None) -> None:
    """Check actual annual and discounted charges for a common increase in maximum output."""
    common, cases = growth.comparison_cases(override)
    costs = growth.check_capacity_costs(common, cases).set_index('formulation')
    price = 1.0 if override is None else override
    assert costs.model_charge_per_mmbtu.to_dict() == pytest.approx(
        {'Linear': price, 'Qshift': price * 1.05 * 1.15 * 1.30, 'Golombek': price}
    )
    # The 2030 block covers 2026–2030. Payments continue through the last modeled year.
    weight = sum(
        (1 + common.accounting.discount_rate) ** -(year - common.discount_base_year + 1)
        for year in range(2026, 2051)
    )
    for row in costs.itertuples():
        assert row.annual_usd_per_bcf_per_year == pytest.approx(price * 1_036_000)
        assert row.pv_usd_per_bcf_per_year == pytest.approx(price * 1_036_000 * weight)


def test_charge_mismatch_stops_comparison() -> None:
    """Catch an unscaled Q0 price even when the actual scenario would build nothing."""
    common, cases = growth.comparison_cases(1.0)
    qshift = next(c for c in cases if c.name == 'Qshift')
    qshift.config.qshift_cost_per_mmbtu = 1.0
    with pytest.raises(ValueError, match='Inconsistent capacity payments'):
        growth.check_capacity_costs(common, cases)


def test_common_demand_and_existing_supply() -> None:
    """Compound from actual 2025 volumes and allow first service in the 2030 period."""
    common, cases = growth.comparison_cases()
    reference = load_base_demand(PROJECT_ROOT / 'input/natural_gas/parameters')
    for case in cases:
        model = growth.build_market(common, case, NGSequencer())
        growth.apply_scenario(model, 6)
        for (r, s, y), demand in model.demand.items():
            assert value(demand) == pytest.approx(reference[r][s] * 1.06 ** (y - 2025))
        for r in model.region_analyze:
            if isinstance(model, NGModel):
                assert model.capacity_expansion[r, 2025].fixed
                assert value(model.capacity_expansion[r, 2025]) == 0
                assert not model.capacity_expansion[r, 2030].fixed
                assert all(value(model.q0[r, y]) == value(model.q0[r, 2025]) for y in model.year)
            else:
                assert model.expansion_in_service[r, 2025].ub == 0
                assert not model.capacity_expansion[r, 2025].fixed
                assert all(
                    value(model.available_capacity[r, y]) == value(model.base_capacity[r])
                    for y in model.year
                )


def test_growth_reports(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Check warm-up exclusion, independent clocks and price weighting on actual solves."""
    common, cases = growth.comparison_cases()
    common.summary_years = [2025, 2030]
    clock = iter([0, 11, 12, 25, 30, 32, 40, 45] * len(cases))
    monkeypatch.setattr(growth, 'perf_counter', clock.__next__)
    summary = growth.benchmark(common, cases, [3.0], 1, tmp_path)
    assert set(summary.formulation) == {'Linear', 'Qshift', 'Golombek'}
    assert (summary.status == 'USABLE').all()
    assert (summary.build_seconds == 2).all()
    assert (summary.solve_seconds == 5).all()
    assert (summary.total_seconds == 7).all()
    trials = pd.read_csv(tmp_path / 'solves.csv')
    annual = pd.read_csv(tmp_path / 'annual.csv')
    assert len(trials) == 3
    assert len(annual) == 6
    assert trials.objective_pv_usd.tolist() == pytest.approx(summary.objective_pv_usd.tolist())
    assert annual.loc[annual.year == 2025, 'added_max_bcf_per_year'].abs().max() < 1e-6
    base = load_base_demand(PROJECT_ROOT / 'input/natural_gas/parameters')
    weights = {r: sum(sectors.values()) for r, sectors in base.items()}
    for row in annual.itertuples():
        expected = sum(q * getattr(row, f'{r}_usd_per_mmbtu') for r, q in weights.items())
        assert row.price_usd_per_mmbtu == pytest.approx(expected / sum(weights.values()))
    growth.write_comparison(summary, 2030, tmp_path)
    assert '2030 demand-weighted gas price' in (tmp_path / 'comparison.html').read_text()
