"""
Created as part of the C-NEMS Project.

Written by:  J. F. Hyink
Written with:  Claude Opus 5.6 (Anthropic)
Contact:  jeff@westernspark.us
Created on:  12/29/26

A Jacobi run of the electricity and natural gas models on the shipped data.
"""

from pathlib import Path

import pytest

from cnems.common.common_config import parse_config_file
from cnems.common.model_sequencer import IterationStatus
from cnems.common.models_modes import ModelType
from cnems.definitions import PROJECT_ROOT
from cnems.integrator.iterative_sequencer import RunStatus
from cnems.integrator.jacobi.jacobi_iterator import JacobiIterator

# TODO:  This runs on the shipped data.  Once the codebase is stable, consider deleting it in favor
#        of the magic network tests (test_magic_network.py).


@pytest.mark.usefixtures('restore_logging')
def test_run_solves_real_models_in_workers_and_writes_results(tmp_path: Path) -> None:
    """Electricity and gas run in worker processes, timed, with result files at the end.

    Electricity region 7 and New England, as in the Gauss-Seidel test:  every gas solve is
    PENALTY, which keeps the run going to the iteration limit.
    """
    common, remainder = parse_config_file(PROJECT_ROOT / 'run_configs' / 'jacobi_small.toml')
    common = common.model_copy(
        update={'output_path': tmp_path, 'summary_years': [2025], 'aggregate_start_year': None}
    )
    remainder['elec_config']['region_filter'] = ['7']
    remainder['natural_gas']['region_filter'] = ['new_england']
    iterator = JacobiIterator()
    iterator._config = iterator.config.model_copy(update={'iteration_limit': 2})

    status, results = iterator.run(common, remainder)

    assert status is RunStatus.ITERATION_LIMIT
    assert list(results) == [1, 2]
    for iteration, iteration_results in results.items():
        assert [r.model_type for r in iteration_results] == [
            ModelType.ELECTRICITY,
            ModelType.NATURAL_GAS,
        ]
        assert iteration_results[1].status is IterationStatus.PENALTY
        for result in iteration_results:
            assert result.update_packages
            assert {'update', 'solve', 'collect'} <= set(result.timings)
            assert ('build' in result.timings) == (iteration == 1)
    # the exchanged packages reached the held models
    first, second = ({r.model_type: r.objective_value for r in rs} for rs in results.values())
    assert all(first[model] != second[model] for model in first)
    assert any((common.output_folder / 'electricity' / 'variables').iterdir())
    assert any((common.output_folder / 'natural_gas').iterdir())
