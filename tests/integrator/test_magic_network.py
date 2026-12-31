"""
Created as part of the C-NEMS Project.

Written by:  J. F. Hyink
Written with:  Claude Opus 5.6 (Anthropic)
Contact:  jeff@westernspark.us
Created on:  12/29/26

Tests of the Jacobi and Gauss-Seidel loops on the magic network (``magic_network.py``), whose
answer is known and whose solves can be scripted to fail.
"""

import json
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from cnems.common.model_sequencer import IterationStatus
from cnems.common.models_modes import ModelType
from cnems.integrator.gauss_seidel.gs_iterator import GaussSeidelIterator
from cnems.integrator.iterative_sequencer import RunStatus
from cnems.integrator.jacobi.jacobi_iterator import JacobiIterator
from tests.integrator.magic_network import SCRIPTED_FAILURE, MagicPriceSequencer, expected_values

DEMAND, PRICE, SUPPLY = ModelType.MAGIC_DEMAND, ModelType.MAGIC_PRICE, ModelType.MAGIC_SUPPLY
PAIR = (DEMAND, PRICE)
TRIO = (DEMAND, PRICE, SUPPLY)
BOTH = pytest.mark.parametrize('iterator_class', [JacobiIterator, GaussSeidelIterator])


def record(folder: Path, model: ModelType) -> dict[str, Any]:
    """What the model's ``full_postprocess`` wrote."""
    return json.loads((folder / f'{model.value}.json').read_text())


def test_network_answer() -> None:
    """The three-model equations solve to round numbers."""
    assert expected_values(TRIO) == pytest.approx({DEMAND: 80.0, PRICE: 40.0, SUPPLY: 40.0})


@pytest.mark.parametrize('models', [PAIR, TRIO], ids=['pair', 'trio'])
def test_iterators_reach_the_known_answer(
    models: tuple[ModelType, ...], run_magic: Callable[..., Any]
) -> None:
    """Both iterators converge to the answer on models built once and held.

    Jacobi holds each model in its own process and Gauss-Seidel holds them all in this one.
    Gauss-Seidel sees each iteration's earlier results, so it takes fewer iterations.
    """
    jacobi = run_magic(JacobiIterator, models)
    gauss_seidel = run_magic(GaussSeidelIterator, models)

    for run in (jacobi, gauss_seidel):
        assert run.status is RunStatus.CONVERGED
        for model, expected in expected_values(models).items():
            written = record(run.folder, model)
            assert written['value'] == pytest.approx(expected, rel=1e-5)
            assert (written['builds'], written['updates']) == (1, len(run.results))
    assert len(gauss_seidel.results) < len(jacobi.results)

    pids = {record(jacobi.folder, model)['pid'] for model in models}
    assert len(pids) == len(models)
    assert os.getpid() not in pids
    assert {record(gauss_seidel.folder, model)['pid'] for model in models} == {os.getpid()}


@BOTH
def test_failed_solve_resends_the_last_packages(
    iterator_class: type, run_magic: Callable[..., Any]
) -> None:
    """Demand's third solve fails; price is solved on its second, and the run still converges."""
    run = run_magic(iterator_class, TRIO, events={DEMAND: {3: 'ERROR'}})

    assert run.value(3, DEMAND) is None
    # the price solve that would have used demand's third value, and the supply it used
    after, supply_from = (4, 3) if iterator_class is JacobiIterator else (3, 2)
    weights = MagicPriceSequencer.weights
    assert run.value(after, PRICE) == pytest.approx(
        MagicPriceSequencer.constant
        + weights[DEMAND] * run.value(2, DEMAND)
        + weights[SUPPLY] * run.value(supply_from, SUPPLY)
    )
    assert run.status is RunStatus.CONVERGED
    for model, expected in expected_values(TRIO).items():
        assert record(run.folder, model)['value'] == pytest.approx(expected, rel=1e-5)


@BOTH
def test_failed_last_solve_writes_no_results(
    iterator_class: type, run_magic: Callable[..., Any]
) -> None:
    """Only the model whose last solve failed goes without results."""
    run = run_magic(iterator_class, PAIR, events={DEMAND: {2: 'ERROR'}}, iteration_limit=2)

    assert run.status is RunStatus.ITERATION_LIMIT
    assert not (run.folder / f'{DEMAND.value}.json').exists()
    assert record(run.folder, PRICE)['updates'] == 2


def test_penalty_blocks_convergence(run_magic: Callable[..., Any]) -> None:
    """Supply is in penalty past the point the run would settle, so the run waits for it."""
    settled = len(run_magic(GaussSeidelIterator, TRIO).results)
    penalized = settled + 5
    run = run_magic(
        GaussSeidelIterator,
        TRIO,
        events={SUPPLY: dict.fromkeys(range(1, penalized + 1), 'PENALTY')},
    )

    assert run.status is RunStatus.CONVERGED
    # two stable iterations are needed, counted from the first one out of penalty
    assert len(run.results) == penalized + 2
    assert run.results[penalized][-1].status is IterationStatus.PENALTY


@BOTH
def test_raise_stops_the_run_and_is_logged(
    iterator_class: type, run_magic: Callable[..., Any], tmp_path: Path
) -> None:
    """An exception in a model's solve reaches the caller, the run's log, and the model's log."""
    with pytest.raises(RuntimeError, match=SCRIPTED_FAILURE):
        run_magic(iterator_class, PAIR, events={PRICE: {2: 'raise'}})

    folder = tmp_path / 'output' / iterator_class.__name__
    for log in ('MAIN.log', f'{PRICE.value}.log'):
        assert f'RuntimeError: {SCRIPTED_FAILURE}' in (folder / log).read_text()
    assert SCRIPTED_FAILURE not in (folder / f'{DEMAND.value}.log').read_text()


@BOTH
def test_unplaced_model_is_rejected(iterator_class: type, run_magic: Callable[..., Any]) -> None:
    """A selected model missing from the circuit fails before anything is built."""
    with pytest.raises(ValueError, match='circuit .* omits selected model'):
        run_magic(iterator_class, PAIR, circuit=(DEMAND,))


def test_gauss_seidel_needs_two_models(run_magic: Callable[..., Any]) -> None:
    """A single model has nothing to iterate with."""
    with pytest.raises(ValueError, match='at least two models'):
        run_magic(GaussSeidelIterator, (DEMAND,))
