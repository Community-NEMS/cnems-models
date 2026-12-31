"""
Created as part of the C-NEMS Project.

Written by:  J. F. Hyink
Written with:  Claude Opus 5.5 (Anthropic)
Contact:  jeff@westernspark.us
Created on:  12/21/26

Tests for :class:`ModelWorker`, the worker process that holds one model's sequencer, run on the
magic model (which needs no input files).

"""

import os
from pathlib import Path
from typing import Any

import pytest

from cnems.common.common_config import CommonConfig
from cnems.common.model_sequencer import IterationStatus
from cnems.common.models_modes import ModelType
from cnems.common.update_package import ExchangeSpec
from cnems.definitions import PROJECT_ROOT
from cnems.integrator.model_worker import ModelWorker, build_step, postprocess_step, update_step
from cnems.models.magic.magic_model import MagicConfig, MagicSequencer


def probe(sequencer: Any) -> tuple[int, int]:
    """The worker's pid and the held sequencer's identity."""
    return os.getpid(), id(sequencer)


def model_probe(sequencer: Any) -> tuple[int, int]:
    """The held model's identity and its sequence number."""
    return id(sequencer.model), sequencer.model.sequence_number


def explode(sequencer: Any) -> None:
    """Fail on purpose."""
    raise RuntimeError('failed on purpose')


@pytest.fixture
def worker(tmp_path: Path) -> Any:
    """A magic-model worker logging to ``tmp_path``, closed after the test."""
    with ModelWorker(
        ModelType.MAGIC, MagicSequencer, ExchangeSpec.empty(), tmp_path / 'magic.log'
    ) as w:
        yield w


@pytest.fixture
def common_config() -> CommonConfig:
    """A common config for the magic model's build (it reads none of it)."""
    config, _ = CommonConfig.from_toml(Path(PROJECT_ROOT, 'tests/electric/basic_elec_config.toml'))
    return config


def test_worker_holds_its_model_across_updates(
    worker: ModelWorker, common_config: CommonConfig, tmp_path: Path
) -> None:
    """One build, then updates on the same model, in one other process holding one sequencer.

    The objective of this test is to show the state the Jacobi loop relies on:  the same worker
    process, sequencer and model object across a build and two update steps, none in the test's
    own process, with each update advancing the magic model's sequence number, and the held
    model's results written at the end.
    """
    before = worker.submit(probe).result()
    assert worker.submit(build_step, common_config, MagicConfig()).result() > 0
    built_model, sequence_number = worker.submit(model_probe).result()
    assert sequence_number == 0

    for _ in range(2):
        result = worker.submit(update_step, []).result()
        assert result.model_type is ModelType.MAGIC
        assert result.status is not IterationStatus.ERROR
        assert 'update' in result.timings

    assert worker.submit(model_probe).result() == (built_model, 2)
    assert worker.submit(probe).result() == before
    assert before[0] != os.getpid()

    worker.submit(postprocess_step).result()
    assert 'postprocessing magic model...done' in (tmp_path / 'magic.log').read_text()


def test_worker_survives_a_failed_call(worker: ModelWorker, tmp_path: Path) -> None:
    """A call that raises re-raises here, is logged to the model's log, and the worker goes on."""
    held = worker.submit(probe).result()
    with pytest.raises(RuntimeError, match='failed on purpose'):
        worker.submit(explode).result()

    assert worker.submit(probe).result() == held
    assert 'worker raised' in (tmp_path / 'magic.log').read_text()
