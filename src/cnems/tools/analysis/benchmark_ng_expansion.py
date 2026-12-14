"""Benchmark linear gas expansion on HiGHS and Ipopt, or compare all gas supply formulations.

Created as part of the C-NEMS Project.
Written by:  Codex
Written with:  GPT-6 (OpenAI)
Contact:  C-NEMS maintainers (see .github/CODEOWNERS)
Created on:  12/7/26
"""

import argparse
import logging
from collections.abc import Iterator
from dataclasses import dataclass
from math import isfinite
from pathlib import Path
from time import perf_counter

import pandas as pd

from cnems.common.common_config import CommonConfig, parse_config_file
from cnems.common.iterative_sequencer import IterativeSequencer
from cnems.common.model_sequencer import IterationStatus
from cnems.definitions import PROJECT_ROOT
from cnems.models.natural_gas.ng_config import NGConfig
from cnems.models.natural_gas.sequencer import NGSequencer


@dataclass(frozen=True)
class GasSolve:
    """Separate build and solve wall times, objective dollars and final added Bcf/year."""

    build_seconds: float
    solve_seconds: float
    status: str
    objective_usd: float
    final_added_bcf_per_year: float


def _solve_once(
    common: CommonConfig, config: NGConfig, solver: str, demand_multiplier: float
) -> GasSolve:
    """Time build_model and solve_model separately, with result collection outside both."""
    seq = NGSequencer()
    start = perf_counter()
    model = seq.build_model(common, config)
    build_seconds = perf_counter() - start
    if demand_multiplier != 1:
        model.demand.store_values(
            {
                key: amount * demand_multiplier
                for key, amount in model.demand.extract_values().items()
            }
        )
    result = IterativeSequencer.solve_iteration(seq, solver_name=solver)
    if result.status is IterationStatus.ERROR or result.objective_value is None:
        raise RuntimeError(f'Gas solve failed with {solver}')
    stock = 0.0
    if model.expansion_enabled:
        stock = sum(
            amount
            for (_, y), amount in model.expansion_in_service.get_values().items()
            if y == common.summary_years[-1]
        )
    return GasSolve(
        build_seconds, result.timings['solve'], result.status.name, result.objective_value, stock
    )


def timed_solves(
    common: CommonConfig,
    config: NGConfig,
    solver: str,
    repeats: int,
    demand_multiplier: float = 1.0,
) -> list[GasSolve]:
    """Warm up once, then measure repeated solves on freshly built models with identical inputs."""
    _solve_once(common, config, solver, demand_multiplier)
    return [_solve_once(common, config, solver, demand_multiplier) for _ in range(repeats)]


def _cases(
    config: NGConfig, prices: tuple[float, float], compare_all: bool
) -> Iterator[tuple[str, float | None, str, NGConfig]]:
    """Construct price and solver cases from one demand, region and accounting configuration."""
    linear = config.linear_expansion
    if linear is None:
        raise ValueError('The benchmark config needs [natural_gas.linear_expansion].')
    fixed = config.model_copy(
        update={'capacity_formulation': 'fixed_q0', 'discount_fixed_q0': True}
    )
    if compare_all:
        for solver in ('highs', 'ipopt'):
            yield 'Fixed Q0', None, solver, fixed
    for price in prices:
        block = linear.model_copy(update={'capacity_cost_per_mmbtu': price})
        linear_config = config.model_copy(
            update={'capacity_formulation': 'linear', 'linear_expansion': block}
        )
        for solver in ('highs', 'ipopt'):
            yield 'Linear', price, solver, linear_config
        if compare_all:
            yield (
                'Qshift',
                price,
                'ipopt',
                config.model_copy(
                    update={'capacity_formulation': 'qshift', 'qshift_cost_per_mmbtu': price}
                ),
            )


def main() -> None:
    """Run the two-price benchmark and optionally save the summary and individual solves."""
    parser = argparse.ArgumentParser(
        description='Measure construction and solve times for gas expansion at two prices.'
    )
    parser.add_argument(
        'config',
        nargs='?',
        type=Path,
        default=PROJECT_ROOT / 'run_configs/linear_expansion_ng_config.toml',
    )
    parser.add_argument('--compare-all', action='store_true', help='Include fixed Q0 and Qshift.')
    parser.add_argument(
        '--high-price', type=float, default=1.0, help='Annual capacity price in $/MMBtu.'
    )
    parser.add_argument(
        '--low-price', type=float, help='Defaults to the linear config capacity price.'
    )
    parser.add_argument('--repeats', type=int, default=5)
    parser.add_argument('--output-dir', type=Path, help='Write summary.csv and solves.csv here.')
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error('--repeats must be positive')
    common, sections = parse_config_file(args.config)
    config = NGConfig(**sections['natural_gas'])
    linear = config.linear_expansion
    if linear is None:
        parser.error('set [natural_gas.linear_expansion] in the benchmark config')
    low = linear.capacity_cost_per_mmbtu if args.low_price is None else args.low_price
    high = args.high_price
    if not (isfinite(high) and isfinite(low) and 0 <= low < high):
        parser.error('prices must be finite and satisfy 0 <= low-price < high-price')

    rows = []
    for label, price, solver, case in _cases(config, (high, low), args.compare_all):
        samples = timed_solves(common, case, solver, args.repeats)
        for trial, sample in enumerate(samples, 1):
            rows.append(
                {
                    'formulation': label,
                    'solver': solver,
                    'capacity_cost_per_mmbtu': price,
                    'operating_cost_per_mmbtu': linear.operating_cost_per_mmbtu
                    if label == 'Linear'
                    else None,
                    'trial': trial,
                    'status': sample.status,
                    'build_seconds': sample.build_seconds,
                    'solve_seconds': sample.solve_seconds,
                    'objective_pv_usd': sample.objective_usd,
                    'final_added_bcf_per_year': sample.final_added_bcf_per_year,
                }
            )
    solves = pd.DataFrame(rows)
    keys = ['formulation', 'solver', 'capacity_cost_per_mmbtu', 'operating_cost_per_mmbtu']
    summary = solves.groupby(keys, sort=False, dropna=False, as_index=False).agg(
        status=('status', lambda values: '/'.join(values.unique())),
        timed_solves=('trial', 'count'),
        build_median_s=('build_seconds', 'median'),
        build_min_s=('build_seconds', 'min'),
        build_max_s=('build_seconds', 'max'),
        solve_median_s=('solve_seconds', 'median'),
        solve_min_s=('solve_seconds', 'min'),
        solve_max_s=('solve_seconds', 'max'),
        objective_pv_usd=('objective_pv_usd', 'median'),
        final_added_bcf_per_year=('final_added_bcf_per_year', 'median'),
    )
    if args.compare_all:
        baseline = summary.loc[summary['formulation'] == 'Fixed Q0'].set_index('solver')
        summary['savings_vs_fixed_pv_usd'] = (
            summary['solver'].map(baseline['objective_pv_usd']) - summary['objective_pv_usd']
        )
    if args.output_dir is not None:
        args.output_dir.mkdir(parents=True, exist_ok=True)
        solves.to_csv(args.output_dir / 'solves.csv', index=False)
        # Keep the original solve-time column names available to older analysis scripts.
        summary.assign(
            median_s=summary.solve_median_s, min_s=summary.solve_min_s, max_s=summary.solve_max_s
        ).to_csv(args.output_dir / 'summary.csv', index=False)
    display = summary.drop(columns='timed_solves').copy()
    display['objective_pv_billion_usd'] = display.pop('objective_pv_usd') / 1e9
    if args.compare_all:
        display['savings_vs_fixed_pv_billion_usd'] = display.pop('savings_vs_fixed_pv_usd') / 1e9
    # Normalize signed zero at display precision. The CSVs retain full solver precision.
    display = display.round(3).replace(-0.0, 0.0)
    print(
        f'{args.repeats} timed builds and solves after one warm-up. '
        f'Final year {common.summary_years[-1]}.'
    )
    print(display.to_string(index=False, na_rep='—', float_format='{:,.3f}'.format))


if __name__ == '__main__':
    logging.basicConfig(level=logging.ERROR)
    main()
