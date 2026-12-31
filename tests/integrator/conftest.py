"""
Created as part of the C-NEMS Project.

Written by:  J. F. Hyink
Written with:  Claude Opus 5.6 (Anthropic)
Contact:  jeff@westernspark.us
Created on:  12/29/26

Fixtures for the integrator tests, including runs of the magic network (``magic_network.py``).
"""

import logging
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

import pytest

from cnems.common.common_config import CommonConfig
from cnems.common.log_setup import _retire_previous_setup
from cnems.common.model_sequencer import IterationResult
from cnems.common.models_modes import ModelType
from cnems.integrator.gauss_seidel.gs_iterator import GaussSeidelIterator
from cnems.integrator.iterative_sequencer import RunStatus
from cnems.integrator.jacobi.jacobi_iterator import JacobiIterator
from cnems.models.registry import REGISTRY, ModelEntry
from tests.integrator.magic_network import MAGIC_NETWORK, MAGIC_PACKAGES, MagicNodeConfig

type IteratorClass = type[JacobiIterator | GaussSeidelIterator]


@pytest.fixture
def restore_logging() -> Iterator[None]:
    """Undo the run's root logging setup, so later tests in this worker do not log through it."""
    root = logging.getLogger()
    level = root.level
    yield
    _retire_previous_setup()
    root.setLevel(level)


@dataclass
class MagicRun:
    """What a magic network run returned, and the folder it wrote to."""

    status: RunStatus
    results: dict[int, list[IterationResult]]
    folder: Path

    def value(self, iteration: int, model: ModelType) -> float | None:
        """One model's objective, which is its value, in one iteration."""
        (result,) = [r for r in self.results[iteration] if r.model_type is model]
        return result.objective_value


@pytest.fixture
def run_magic(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, restore_logging: None
) -> Callable[..., MagicRun]:
    """A function that runs magic network models with an iterator.

    It takes the iterator class and the models to run, and optionally ``events`` (scripted solves
    by model, see ``MagicNodeConfig``), ``iteration_limit``, and ``circuit`` (by default the
    models as given).  Each run writes to
    ``tmp_path / 'output' / <iterator class name>``.
    """
    for model, sequencer_class in MAGIC_NETWORK.items():
        monkeypatch.setitem(
            REGISTRY,
            model,
            ModelEntry(model.value, MagicNodeConfig, sequencer_class, optional=True),
        )
    (tmp_path / 'residential').mkdir()

    def run(
        iterator_class: IteratorClass,
        models: Sequence[ModelType],
        *,
        events: Mapping[ModelType, Mapping[int, str]] | None = None,
        iteration_limit: int = 60,
        circuit: Sequence[ModelType] | None = None,
    ) -> MagicRun:
        common = CommonConfig(
            mode='integrated jacobi',
            models_to_run=list(models),
            common_data_path=tmp_path,
            residential_data_path=tmp_path / 'residential',
            output_path=tmp_path / 'output',
            scenario_name=iterator_class.__name__,
            temporal_resolution='default',
            summary_years=[2030],
        )
        iterator = iterator_class()
        iterator._config = iterator.config.model_copy(
            update={
                'iteration_limit': iteration_limit,
                'epsilon': 1e-6,
                'convergence_iterations': 2,
                'exchanges': [t.__name__ for t in MAGIC_PACKAGES],
            }
        )
        remainder = {m.value: {'events': dict(e)} for m, e in (events or {}).items()}
        status, results = iterator.run(common, remainder, circuit=circuit or models)
        return MagicRun(status, results, common.output_folder)

    return run
