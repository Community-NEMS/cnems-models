"""Compare fresh fixed-Q0 and Qshift gas solves using the same period accounting.

Created as part of the C-NEMS Project.
Written with:  GPT-6 (OpenAI)
Created on:  12/7/26
"""

import argparse
import logging
from math import isfinite
from pathlib import Path
from statistics import median

import pandas as pd

from cnems.common.common_config import parse_config_file
from cnems.definitions import PROJECT_ROOT
from cnems.models.natural_gas.ng_config import NGConfig
from cnems.tools.analysis.benchmark_ng_expansion import timed_solves


def main() -> None:
    """Time each model's construction and solve after one warm-up."""
    parser = argparse.ArgumentParser(
        description='Compare fixed-Q0 and Qshift build and solve times.'
    )
    parser.add_argument(
        'config', nargs='?', type=Path, default=PROJECT_ROOT / 'run_configs/qshift_ng_config.toml'
    )
    parser.add_argument('--repeats', type=int, default=5)
    parser.add_argument('--demand-multiplier', type=float, default=1.0)
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error('--repeats must be positive')
    if not isfinite(args.demand_multiplier) or args.demand_multiplier < 0:
        parser.error('--demand-multiplier must be finite and nonnegative')
    common, sections = parse_config_file(args.config)
    settings = sections['natural_gas']
    if settings.get('qshift_cost_per_mmbtu') is None:
        parser.error('set [natural_gas].qshift_cost_per_mmbtu in the benchmark config')
    qshift = NGConfig.model_validate(settings | {'capacity_formulation': 'qshift'})
    fixed = qshift.model_copy(
        update={'capacity_formulation': 'fixed_q0', 'discount_fixed_q0': True}
    )

    rows = []
    for label, config, solver in (
        ('Fixed Q0', fixed, 'highs'),
        ('Fixed Q0', fixed, 'ipopt'),
        ('Qshift', qshift, 'ipopt'),
    ):
        samples = timed_solves(common, config, solver, args.repeats, args.demand_multiplier)
        builds = [sample.build_seconds for sample in samples]
        solves = [sample.solve_seconds for sample in samples]
        last = samples[-1]
        rows.append(
            (
                label,
                solver,
                last.status,
                median(builds),
                min(builds),
                max(builds),
                median(solves),
                min(solves),
                max(solves),
                last.final_added_bcf_per_year,
            )
        )

    print(
        f'{args.repeats} timed builds and solves per case, '
        f'demand multiplier {args.demand_multiplier:g}'
    )
    columns = [
        'Model',
        'Solver',
        'Status',
        'Build median s',
        'Build min s',
        'Build max s',
        'Solve median s',
        'Solve min s',
        'Solve max s',
        'Final added Bcf/yr',
    ]
    print(pd.DataFrame(rows, columns=columns).to_string(index=False, float_format='{:.3f}'.format))


if __name__ == '__main__':
    logging.basicConfig(level=logging.ERROR)
    main()
