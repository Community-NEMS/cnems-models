"""Result extraction and reporting for the C-NGMM natural gas model.

Split out of ``ng_model.py``: everything here reads a *solved* :class:`NGModel`
and shapes it into tables, nothing here builds or solves the model.

The ``_extract_*`` helpers each return a tidy ``DataFrame`` for one result
dimension (production, pipeline flows, prices, storage, regional balance);
:func:`report` prints the market summary and writes the tables, including capacity additions
and their costs when supply expansion is enabled.

Equation references of the form "NGMM Eq 7" cite EIA's *Natural Gas Market Module
of NEMS: Model Documentation 2025*, not this code.
"""

import logging
from collections import defaultdict
from pathlib import Path
from typing import TYPE_CHECKING

import pandas as pd
from pyomo.environ import value

from cnems.models.natural_gas.ng_model import partners_by_region

if TYPE_CHECKING:
    from cnems.models.natural_gas.ng_model import NGModel

logger = logging.getLogger(__name__)


def _extract_production(m: NGModel) -> pd.DataFrame:
    """Report per-step volume and the step's PBASE marginal price (NGMM Eq 1).

    ``cost_per_mmbtu`` is the midpoint price of the step, the average of PBASE_k and
    PBASE_{k+1}, rather than a single flat cost, because the step spans a price range.

    The ``supply_source`` column is not purely a step label: alongside ``step1``..``step5``
    it carries ``lng_import`` (LNG imports, one row per international ``partner``) and
    ``qmin_committed`` (the QMIN production floor, NGMM Eq 8). In the linear formulation,
    ``expansion_production`` gives the separate dispatch and its variable operating price.
    """
    rows = []
    lng_import_partners = partners_by_region(m.lng_import_pairs)
    for r in m.region_analyze:
        for t in m.steps:
            k_seg = int(t.replace('step', ''))
            for y in m.year:
                pb_k = value(m.p_base[r, k_seg, y])
                pb_k1 = value(m.p_base[r, k_seg + 1, y])
                rows.append(
                    {
                        'region': r,
                        'supply_source': t,
                        'year': y,
                        'production_bcf': value(m.sstep[r, t, y]),
                        'cost_per_mmbtu': 0.5 * (pb_k + pb_k1),
                    }
                )
        for partner in lng_import_partners[r]:
            for y in m.year:
                lng = value(m.lng_import[r, partner, y])
                if lng > 0.01:
                    rows.append(
                        {
                            'region': r,
                            'supply_source': 'lng_import',
                            'partner': partner,
                            'year': y,
                            'production_bcf': lng,
                            'cost_per_mmbtu': value(m.lng_cost[r, partner]),
                        }
                    )
        # QMIN floor (committed production, NGMM Eq 8)
        for y in m.year:
            qmin = value(m.q_min[r, y])
            if qmin > 0.01:
                rows.append(
                    {
                        'region': r,
                        'supply_source': 'qmin_committed',
                        'year': y,
                        'production_bcf': qmin,
                        'cost_per_mmbtu': value(m.p_base[r, 1, y]),
                    }
                )
            if m.linear_expansion_enabled:
                rows.append(
                    {
                        'region': r,
                        'supply_source': 'expansion_production',
                        'year': y,
                        'production_bcf': value(m.expansion_production[r, y]),
                        'cost_per_mmbtu': value(m.expansion_operating_price),
                    }
                )
    return pd.DataFrame(rows)


def _extract_flows(m: NGModel) -> pd.DataFrame:
    """Extract per-arc pipeline flows and effective tariffs.

    Pipe_flow is an Expression (sum of tariff-curve segments).  We also report the effective average
    tariff = transport cost on this arc / volume, which captures the
    hurdle-rate behaviour of the QP tariff curve (NGMM Eq 6).
    """
    rows = []
    for o, d in m.arcs:
        for y in m.year:
            flow = value(m.pipe_flow[o, d, y])
            if flow > 0.1:
                # Effective average tariff = ∫ tariff curve / volume
                # = (Σ_k PTAR_k·tar_k + 0.5·tar_k²·slope_k) / flow
                num = 0.0
                for k_seg in m.tariff_segs:
                    q = value(m.tar_step[o, d, k_seg, y])
                    if q < 1e-9:
                        continue
                    pt_k = value(m.p_tar[o, d, k_seg, y])
                    pt_k1 = value(m.p_tar[o, d, k_seg + 1, y])
                    qt_k = value(m.q_tar[o, d, k_seg, y])
                    qt_k1 = value(m.q_tar[o, d, k_seg + 1, y])
                    width = qt_k1 - qt_k
                    if width < 1e-9:
                        continue
                    slope = (pt_k1 - pt_k) / width
                    num += pt_k * q + 0.5 * q * q * slope
                eff_tariff = num / flow if flow > 1e-6 else value(m.pipe_tariff[o, d])
                rows.append(
                    {
                        'origin': o,
                        'destination': d,
                        'year': y,
                        'flow_bcf': flow,
                        'capacity_bcf': value(m.pipe_capacity[o, d]),
                        'utilization': flow / value(m.pipe_capacity[o, d]),
                        'tariff_per_mmbtu': value(m.pipe_tariff[o, d]),
                        'effective_tariff_per_mmbtu': eff_tariff,
                    }
                )
    return pd.DataFrame(rows)


def _extract_prices(m: NGModel) -> pd.DataFrame:
    rows = []
    for r in m.region_analyze:
        for y in m.year:
            try:
                dual_val = m.dual[m.demand_balance[r, y]]
                price = abs(dual_val) / value(m.bcf_to_mmbtu * m.year_cost_weight[y])
            except KeyError:
                price = float('nan')
            rows.append({'region': r, 'year': y, 'gas_price_per_mmbtu': price})
    return pd.DataFrame(rows)


def _extract_expansion(m: NGModel) -> pd.DataFrame:
    """Report annual builds, capacity in service and payments in annual and objective dollars."""
    rows = []
    for (r, y), build in m.capacity_expansion.items():
        annual_cost = value(m.annual_expansion_cost[r, y])
        weight = value(m.year_cost_weight[y])
        row = {
            'region': r,
            'year': y,
            'base_q0_bcf_per_year': value(m.q0[r, y]),
            'added_bcf_per_year': value(build),
            'in_service_bcf_per_year': value(m.expansion_in_service[r, y]),
            'effective_q0_bcf_per_year': value(m.effective_q0[r, y]),
            'annual_capacity_cost_usd': annual_cost,
            'pv_capacity_cost_usd': annual_cost * weight,
        }
        if m.linear_expansion_enabled:
            operating_cost = value(m.annual_expansion_operating_cost[r, y])
            row['expansion_production_bcf_per_year'] = value(m.expansion_production[r, y])
            row['annual_expansion_operating_cost_usd'] = operating_cost
            row['pv_expansion_operating_cost_usd'] = operating_cost * weight
        rows.append(row)
    return pd.DataFrame(rows)


def _extract_storage(m: NGModel) -> pd.DataFrame:
    rows = []
    for r in m.region_analyze:
        for y in m.year:
            rows.append(
                {
                    'region': r,
                    'year': y,
                    'injection_bcf': value(m.stor_inject[r, y]),
                    'withdrawal_bcf': value(m.stor_withdraw[r, y]),
                    'working_cap_bcf': value(m.storage_working_cap[r]),
                }
            )
    return pd.DataFrame(rows)


def _extract_balance(m: NGModel) -> pd.DataFrame:
    """Regional supply/demand balance table (includes LNG export demand).

    ``unserved_bcf`` is demand that could not be supplied to the region, carried by the
    unserved-demand variable at its penalty, and ``slack_demand_bcf`` is surplus gas disposed of
    at no cost. Both are zero at ordinary demand levels, and neither is counted in
    ``net_supply_bcf``, which is physical gas.

    ``net_supply_bcf`` is the gas left for use inside the region:  production and imports, plus
    net interstate flow and net storage withdrawal, less LNG and pipeline exports.  It is gross
    of losses and plant fuel, so it exceeds ``total_sector_demand_bcf`` by roughly those.
    """
    # Precompute arc adjacency dicts to avoid O(arcs×regions)
    # scan inside the inner loop.  Each region scan was iterating all 26 arcs twice.
    # Original in-loop scan kept as comments inside the loop below.
    _inc: dict = defaultdict(list)  # region → [(origin, dest), ...]  arcs arriving at region
    _out: dict = defaultdict(list)  # region → [(origin, dest), ...]  arcs leaving region
    for o, d in m.arcs:
        _inc[d].append((o, d))
        _out[o].append((o, d))

    rows = []
    for r in m.region_analyze:
        for y in m.year:
            # Domestic production includes dispatch from any linear expansion block.
            prod_total = value(m.production_total[r, y])
            lng_imp = value(m.lng_import_total[r, y])
            # Use precomputed adjacency instead of full arc scan
            pipe_in = sum(value(m.pipe_flow[o, d, y]) for (o, d) in _inc[r])
            pipe_out = sum(value(m.pipe_flow[o, d, y]) for (o, d) in _out[r])
            stor_wd = value(m.stor_withdraw[r, y])
            stor_inj = value(m.stor_inject[r, y])
            total_dem = sum(value(m.demand[r, s, y]) for s in m.sectors)
            lng_exp = value(m.lng_export_demand[r, y])
            pipe_imp = value(m.pipe_import_total[r, y])
            pipe_exp = value(m.pipe_export_total[r, y])
            rows.append(
                {
                    'region': r,
                    'year': y,
                    'production_bcf': prod_total,
                    'pipe_import_bcf': pipe_imp,
                    'pipe_export_bcf': pipe_exp,
                    'lng_import_bcf': lng_imp,
                    'pipe_inflow_bcf': pipe_in,
                    'pipe_outflow_bcf': pipe_out,
                    'stor_withdrawal': stor_wd,
                    'stor_injection': stor_inj,
                    'total_sector_demand_bcf': total_dem,
                    'lng_export_bcf': lng_exp,
                    'unserved_bcf': value(m.unserved[r, y]),
                    'slack_demand_bcf': value(m.slack_demand[r, y]),
                    'net_supply_bcf': prod_total
                    + pipe_imp
                    - pipe_exp
                    + lng_imp
                    + pipe_in
                    - pipe_out
                    + stor_wd
                    - stor_inj
                    - lng_exp,
                }
            )
    return pd.DataFrame(rows)


def report(m: NGModel, output_dir: Path | None = None) -> None:
    """Print summary and optionally write CSVs.

    Parameters
    ----------
    m : NGModel
        Solved model (solve() must have been called first).
    output_dir : Path | None
        If provided, write CSV files here.
    """
    # gather results objects
    results_production = _extract_production(m)
    results_flows = _extract_flows(m)
    results_prices = _extract_prices(m)
    results_storage = _extract_storage(m)
    results_balance = _extract_balance(m)

    sep = '-' * 70

    print(f'\n{sep}')
    print(' C-NGMM Results Summary')
    print(sep)

    # Aggregate production by year
    prod_yr = results_production.groupby('year')['production_bcf'].sum().reset_index()
    print('\n  Total US Production + LNG Imports [BCF/year]:')
    for _, row in prod_yr.iterrows():
        print(f'    {int(row["year"])}: {row["production_bcf"]:,.0f} BCF')

    # Prices by region and year
    print('\n  Regional Wellhead/Citygate Gas Price [$/MMBtu]:')
    pivot = results_prices.pivot(index='region', columns='year', values='gas_price_per_mmbtu')
    labels = m.region_labels
    pivot.index = [labels.get(r, r) for r in pivot.index]
    print(pivot.round(2).to_string())

    # LNG export demand by year (new)
    if 'lng_export_bcf' in results_balance.columns:
        lng_exp_yr = results_balance.groupby('year')['lng_export_bcf'].sum()
        print('\n  US LNG Export Demand [BCF/year]:')
        for yr, bcf in lng_exp_yr.items():
            print(f'    {int(yr)}: {bcf:,.0f} BCF  ({bcf / 365:.1f} BCF/day)')

    # Most congested pipelines
    if not results_flows.empty:
        top_pipes = results_flows.sort_values('utilization', ascending=False).head(5)[
            ['origin', 'destination', 'year', 'flow_bcf', 'utilization']
        ]
        print('\n  Top-5 Most Congested Pipeline Corridors:')
        print(top_pipes.to_string(index=False))

    print(f'\n{sep}\n')

    if output_dir is not None:
        output_dir = Path(output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)
        results_production.to_csv(output_dir / 'ng_production.csv', index=False)
        results_flows.to_csv(output_dir / 'ng_pipeline_flows.csv', index=False)
        results_prices.to_csv(output_dir / 'ng_prices.csv', index=False)
        results_storage.to_csv(output_dir / 'ng_storage.csv', index=False)
        results_balance.to_csv(output_dir / 'ng_regional_balance.csv', index=False)
        if m.expansion_enabled:
            _extract_expansion(m).to_csv(output_dir / 'ng_capacity_expansion.csv', index=False)
        print(f'  Output CSVs written to: {output_dir}')
