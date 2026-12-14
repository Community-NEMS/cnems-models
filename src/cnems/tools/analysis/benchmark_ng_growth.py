"""Compare gas expansion models at equal annual prices for new maximum output.

Created as part of the C-NEMS Project.
Written by:  Codex
Written with:  GPT-6 (OpenAI)
Contact:  C-NEMS maintainers (see .github/CODEOWNERS)
Created on:  12/14/26
"""

import argparse
import logging
from dataclasses import dataclass
from math import isclose, isfinite
from pathlib import Path
from time import perf_counter
from typing import cast

import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots
from pyomo.core.base.var import VarData
from pyomo.environ import Expression, Var

from cnems.common.common_config import CommonConfig, parse_config_file
from cnems.common.model_sequencer import IterationStatus
from cnems.definitions import PROJECT_ROOT
from cnems.models.natural_gas import ng_model_golombek as golombek
from cnems.models.natural_gas.data import load_supply_curve_shape, supply_qbase
from cnems.models.natural_gas.ng_config import NGConfig
from cnems.models.natural_gas.ng_model import GI, NGModel
from cnems.models.natural_gas.ng_model_golombek import numeric_value
from cnems.models.natural_gas.sequencer import NGSequencer

Market = NGModel | golombek.GolombekNGModel


@dataclass(frozen=True)
class Case:
    """One model and the increase in maximum output per unit of investment."""

    name: str
    config: NGConfig | golombek.GolombekSettings
    max_output_per_unit: float = 1.0


def comparison_cases(capacity_cost: float | None = None) -> tuple[CommonConfig, list[Case]]:
    """Use one input set, calendar, discount rate and price per MMBtu of maximum output."""
    configs = PROJECT_ROOT / 'run_configs'
    common, sections = parse_config_file(configs / 'golombek_ng_config.toml')
    options = sections['golombek']
    if capacity_cost is not None:
        options['capacity_cost_per_mmbtu'] = capacity_cost
    settings = golombek.GolombekSettings.model_validate(options)
    price = settings.capacity_cost_per_mmbtu
    linear = NGConfig.from_toml(configs / 'linear_expansion_ng_config.toml').linear_expansion
    if linear is None:
        raise ValueError('The linear example must specify the operating cost of new production.')
    shape = load_supply_curve_shape(settings.inputs.input_path / 'parameters')
    factor = supply_qbase(1.0, 6, shape['crv_below'], shape['crv_above'])
    inputs = settings.inputs.model_dump()
    linear_config = NGConfig.model_validate(
        inputs
        | {
            'capacity_formulation': 'linear',
            'linear_expansion': linear.model_copy(update={'capacity_cost_per_mmbtu': price}),
        }
    )
    qshift_config = NGConfig.model_validate(
        inputs
        | {
            'capacity_formulation': 'qshift',
            'qshift_cost_per_mmbtu': price * factor,
        }
    )
    return common, [
        Case('Linear', linear_config),
        Case('Qshift', qshift_config, factor),
        Case('Golombek', settings),
    ]


def build_market(common: CommonConfig, case: Case, seq: NGSequencer) -> Market:
    """Build through each model's regular standalone entry point."""
    if isinstance(case.config, golombek.GolombekSettings):
        return golombek.build_model(common, case.config)
    return seq.build_model(common, case.config)


def apply_scenario(model: Market, growth_pct: float) -> None:
    """Replace sector growth with annual compounding from 2025 and freeze existing supply."""
    if list(model.year)[:2] != [2025, 2030]:
        raise ValueError('The comparison needs 2025 as its baseline and 2030 as its next period.')
    model.demand.store_values(
        {
            (r, s, y): numeric_value(model.demand[r, s, 2025])
            * (1 + growth_pct / 100) ** (y - 2025)
            for r, s, y in model.demand
        }
    )
    if isinstance(model, NGModel):
        # Keep the P0 path. Updating through the model also refreshes the linear cost slopes.
        model.update_supply_capacity(
            {(r, 'base', y): numeric_value(model.q0[r, 2025]) for r, y in model.q0}
        )
        additions = cast(Var, model.capacity_expansion)
        for r in model.region_analyze:
            cast(VarData, additions[r, 2025]).fix(0)
    # Golombek already fixes initial capacity and commissions 2025 decisions in 2030.


def check_capacity_costs(common: CommonConfig, cases: list[Case]) -> pd.DataFrame:
    """Price one extra Bcf/year of maximum output from the 2030 block through the horizon."""
    rows = []
    for case in cases:
        model = build_market(common, case, NGSequencer())
        apply_scenario(model, 0)
        region = next(iter(model.region_analyze))
        # Disposable models let us probe the cost expressions even if a solve builds nothing.
        for y in common.summary_years[1:]:
            model.expansion_in_service[region, y] = 1 / case.max_output_per_unit
        annual = numeric_value(cast(Expression, model.annual_expansion_cost)[region, 2030])
        pv = numeric_value(model.expansion_cost)
        heat = numeric_value(model.bcf_to_mmbtu)
        if isinstance(model, NGModel):
            initial = sum(numeric_value(model.q_base[r, 6, 2025]) for r in model.region_analyze)
            if model.qshift_enabled:
                extra = numeric_value(model.q_base[region, 6, 2030]) - numeric_value(
                    model.q_base[region, 6, 2025]
                )
                if not isclose(extra, 1.0):
                    raise ValueError(
                        'The Qshift charge needs to reflect the increase in maximum output.'
                    )
        else:
            initial = sum(numeric_value(model.base_capacity[r]) for r in model.region_analyze)
        rows.append(
            {
                'formulation': case.name,
                'initial_max_bcf_per_year': initial,
                'max_output_per_unit': case.max_output_per_unit,
                'model_charge_per_mmbtu': annual * case.max_output_per_unit / heat,
                'capacity_cost_per_mmbtu': annual / heat,
                'annual_usd_per_bcf_per_year': annual,
                'pv_usd_per_bcf_per_year': pv,
            }
        )
    check = pd.DataFrame(rows)
    for column in (
        'capacity_cost_per_mmbtu',
        'annual_usd_per_bcf_per_year',
        'pv_usd_per_bcf_per_year',
    ):
        if not all(isclose(x, check[column].iloc[0]) for x in check[column]):
            raise ValueError(f'Inconsistent capacity payments in {column}\n{check}')
    return check


def annual_results(model: Market, case: Case) -> list[dict]:
    """Return regional citygate prices and their domestic-demand-weighted national mean."""
    if any(c not in model.dual for c in model.demand_balance.values()):
        raise RuntimeError(f'{case.name} did not return all regional price duals.')
    prices = model.poll_gas_price()
    rows = []
    for y in model.year:
        demand = {
            r: sum(numeric_value(model.demand[r, s, y]) for s in model.sectors)
            for r in model.region_analyze
        }
        total = sum(demand.values())
        rows.append(
            {
                'year': y,
                'demand_bcf_per_year': total,
                'price_usd_per_mmbtu': sum(q * prices[GI(r, y)] for r, q in demand.items()) / total,
                'added_max_bcf_per_year': case.max_output_per_unit
                * sum(numeric_value(model.expansion_in_service[r, y]) for r in demand),
                'unserved_bcf_per_year': sum(numeric_value(model.unserved[r, y]) for r in demand),
                **{f'{r}_usd_per_mmbtu': prices[GI(r, y)] for r in demand},
            }
        )
    return rows


def run_once(common: CommonConfig, case: Case, growth_pct: float) -> tuple[dict, list[dict]]:
    """Time fresh construction and Ipopt separately, excluding scenario edits and reporting."""
    seq = NGSequencer()
    start = perf_counter()
    model = build_market(common, case, seq)
    build = perf_counter() - start
    apply_scenario(model, growth_pct)
    start = perf_counter()
    if isinstance(model, golombek.GolombekNGModel):
        status = golombek.solve_model(model)
    else:
        status = seq.solve_model(solver_name='ipopt')[1].name
    solve = perf_counter() - start
    if status == IterationStatus.ERROR.name:
        raise RuntimeError(f'{case.name} solve failed at {growth_pct:g}% growth.')
    annual = annual_results(model, case)
    return {
        'status': status,
        'build_seconds': build,
        'solve_seconds': solve,
        'total_seconds': build + solve,
        'objective_pv_usd': numeric_value(model.total_cost),
        'capacity_cost_pv_usd': numeric_value(model.expansion_cost),
        'final_price_usd_per_mmbtu': annual[-1]['price_usd_per_mmbtu'],
        'final_added_max_bcf_per_year': annual[-1]['added_max_bcf_per_year'],
        'peak_unserved_bcf_per_year': max(row['unserved_bcf_per_year'] for row in annual),
    }, annual


def write_comparison(summary: pd.DataFrame, final_year: int, output: Path) -> None:
    """Save an offline chart with all four metrics and exact values on hover."""
    metrics = [
        ('final_price_usd_per_mmbtu', 1, f'{final_year} demand-weighted gas price · $/MMBtu'),
        ('objective_pv_usd', 1e-9, 'Net objective · present value in $ billions'),
        ('build_seconds', 1e3, 'Model construction · milliseconds'),
        ('solve_seconds', 1, 'Ipopt solve · seconds'),
    ]
    fig = make_subplots(
        rows=2,
        cols=2,
        vertical_spacing=0.2,
        subplot_titles=[title for _, _, title in metrics],
    )
    colors = {'Linear': '#12639C', 'Qshift': '#B95416', 'Golombek': '#007F72'}
    for name, color in colors.items():
        group = summary.loc[summary.formulation == name].sort_values('growth_pct')
        for i, (column, scale, _) in enumerate(metrics):
            fig.add_trace(
                go.Bar(
                    name=name,
                    legendgroup=name,
                    showlegend=i == 0,
                    marker_color=color,
                    x=[f'{g:g}%' for g in group.growth_pct],
                    y=group[column] * scale,
                    hovertemplate='%{y:,.3f}<extra>%{fullData.name}</extra>',
                ),
                row=1 + i // 2,
                col=1 + i % 2,
            )
    price = summary.capacity_cost_per_mmbtu.iloc[0]
    repeats = summary.trials.iloc[0]
    fig.update_layout(
        template='plotly_white',
        barmode='group',
        hovermode='x unified',
        height=800,
        title={
            'text': 'Natural gas expansion by annual domestic demand growth'
            f'<br><sup>${price:.2f}/MMBtu of added maximum output per year'
            f'  ·  Timed trials per case = {repeats}  ·  Median values</sup>',
            'x': 0.05,
            'xanchor': 'left',
            'y': 0.97,
            'yanchor': 'top',
        },
        legend={'orientation': 'h', 'x': 0.5, 'xanchor': 'center', 'y': 1.09, 'yanchor': 'bottom'},
        margin={'t': 170, 'l': 75, 'r': 40, 'b': 65},
        font={'color': '#18344A', 'size': 14},
    )
    fig.update_xaxes(type='category')
    fig.update_yaxes(gridcolor='#DFE8EE', zerolinecolor='#73899B', separatethousands=True)
    fig.write_html(output / 'comparison.html', config={'displaylogo': False})


def benchmark(
    common: CommonConfig, cases: list[Case], rates: list[float], repeats: int, output: Path
) -> pd.DataFrame:
    """Verify payments, warm up each case and save individual trials and median results."""
    costs = check_capacity_costs(common, cases)
    print(costs.to_string(index=False), flush=True)
    output.mkdir(parents=True, exist_ok=True)
    costs.to_csv(output / 'capacity_check.csv', index=False)
    records, years = [], []
    for rate in rates:
        for case in cases:
            keys = {
                'growth_pct': rate,
                'formulation': case.name,
                'solver': 'ipopt',
                'capacity_cost_per_mmbtu': costs.capacity_cost_per_mmbtu.iloc[0],
            }
            print(f'{case.name}, {rate:g}% growth, warm-ups = 1, trials = {repeats}', flush=True)
            run_once(common, case, rate)
            for trial in range(1, repeats + 1):
                result, annual = run_once(common, case, rate)
                records.append(keys | {'trial': trial} | result)
                years.extend(keys | row for row in annual)
    trials = pd.DataFrame(records)
    trials.to_csv(output / 'solves.csv', index=False)
    columns = ['growth_pct', 'formulation', 'solver', 'capacity_cost_per_mmbtu']
    groups = trials.drop(columns='trial').groupby(columns, sort=False)
    summary = groups.median(numeric_only=True)
    summary['status'] = groups.status.agg(lambda values: '/'.join(values.unique()))
    summary['trials'] = groups.size()
    summary = summary.reset_index()
    summary.to_csv(output / 'summary.csv', index=False)
    by_year = pd.DataFrame(years).groupby([*columns, 'year'], sort=False).median()
    by_year.to_csv(output / 'annual.csv')
    return summary


def main() -> None:
    """Run the growth comparison with percentages entered as 1 for one percent."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        '--growth-rates',
        nargs='+',
        type=float,
        default=[1, 2, 3, 4, 5, 6],
        help='Annual domestic demand growth in percent, e.g. 1 2 3.',
    )
    parser.add_argument(
        '--capacity-cost',
        type=float,
        help='Annual $/MMBtu of added maximum output (default $1.00).',
    )
    parser.add_argument('--repeats', type=int, default=3)
    parser.add_argument('--output-dir', type=Path)
    parser.add_argument(
        '--check-costs',
        action='store_true',
        help='Verify the annual and discounted capacity charges without solving.',
    )
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error('--repeats must be positive')
    if args.capacity_cost is not None and not (
        isfinite(args.capacity_cost) and args.capacity_cost > 0
    ):
        parser.error('--capacity-cost must be finite and positive')
    if not all(isfinite(g) and g > -100 for g in args.growth_rates):
        parser.error('growth rates must be finite and above -100%')
    common, cases = comparison_cases(args.capacity_cost)
    if args.check_costs:
        print(
            check_capacity_costs(common, cases).to_string(
                index=False, float_format='{:,.6f}'.format
            )
        )
        return
    common.scenario_name = 'ng_growth_comparison'
    output = args.output_dir or common.make_scenario_dir()
    summary = benchmark(common, cases, list(dict.fromkeys(args.growth_rates)), args.repeats, output)
    write_comparison(summary, common.summary_years[-1], output)
    display = summary[
        [
            'growth_pct',
            'formulation',
            'status',
            'final_price_usd_per_mmbtu',
            'build_seconds',
            'solve_seconds',
            'total_seconds',
        ]
    ].copy()
    display['objective_pv_billion_usd'] = summary.objective_pv_usd / 1e9
    print(display.to_string(index=False, float_format='{:,.4f}'.format))
    print(f'Results saved in {output}')


if __name__ == '__main__':
    logging.basicConfig(level=logging.ERROR)
    main()
