"""
Created as part of the C-NEMS Project.

Written by:  J. F. Hyink
Written with:  Claude Opus 5.5 (Anthropic)
Contact:  jeff@westernspark.us
Created on:  9/29/26

Tests for the standalone executor (``cnems.executors.standalone``) and the sequencer's ``run``.
"""

from dataclasses import replace
from pathlib import Path
from typing import Any, ClassVar

import pytest

from cnems.common.common_config import CommonConfig
from cnems.common.model_sequencer import IterationStatus
from cnems.common.models_modes import ModelType
from cnems.executors import standalone
from cnems.models.magic.magic_model import MagicSequencer
from cnems.models.registry import REGISTRY

CONFIG_PATH = Path(__file__).parent / 'electric' / 'basic_elec_config.toml'


class _RecordingSequencer(MagicSequencer):
    """``MagicSequencer`` that records the steps ``run`` takes instead of building or solving."""

    calls: ClassVar[list[str]] = []
    status: ClassVar[IterationStatus] = IterationStatus.USABLE

    def build_model(self, common_config: CommonConfig, model_config: Any, *args, **kwargs) -> Any:
        """Record the build."""
        self.calls.append('build_model')

    def solve_model(self, **kwargs) -> tuple[ModelType, IterationStatus]:
        """Record the solve and report :attr:`status`."""
        self.calls.append('solve_model')
        return ModelType.MAGIC, self.status

    def get_objective_value(self) -> None:
        """No objective."""
        return

    def full_postprocess(self, **kwargs) -> None:
        """Record the postprocess."""
        self.calls.append('full_postprocess')


@pytest.fixture
def recorder(monkeypatch: pytest.MonkeyPatch) -> type[_RecordingSequencer]:
    """Register :class:`_RecordingSequencer` for MAGIC, with a fresh call log."""
    monkeypatch.setattr(_RecordingSequencer, 'calls', [])
    monkeypatch.setitem(
        REGISTRY,
        ModelType.MAGIC,
        replace(REGISTRY[ModelType.MAGIC], sequencer_class=_RecordingSequencer),
    )
    return _RecordingSequencer


@pytest.fixture
def configs(tmp_path: Path) -> tuple[CommonConfig, dict]:
    """The basic electricity run config, writing beneath ``tmp_path``."""
    common_config, remainder = CommonConfig.from_toml(CONFIG_PATH)
    return common_config.model_copy(update={'output_path': tmp_path}), remainder


def _elec_remainder(remainder: dict, case: str) -> dict:
    """Return ``remainder`` with its ``elec_config`` section removed or made invalid."""
    remainder = dict(remainder)
    if case == 'missing':
        del remainder['elec_config']
    else:
        remainder['elec_config'] = {**remainder['elec_config'], 'capacity_expansion': 'not-a-bool'}
    return remainder


@pytest.mark.parametrize('case', ['missing', 'invalid'])
def test_bad_config_runs_nothing(
    case: str,
    recorder: type[_RecordingSequencer],
    configs: tuple[CommonConfig, dict],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A bad config for one model fails the run before any model, even a valid one, is built."""
    common_config, remainder = configs
    common_config.models_to_run = [ModelType.MAGIC, ModelType.ELECTRICITY]

    with pytest.raises(ValueError, match='no models were run'):
        standalone.run_models(common_config, _elec_remainder(remainder, case))

    assert recorder.calls == []
    assert 'ModelType.ELECTRICITY' in caplog.text


def test_failed_solve_skips_postprocess(
    recorder: type[_RecordingSequencer],
    configs: tuple[CommonConfig, dict],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failed solve writes no results and fails the run, so the CLI exits non-zero."""
    monkeypatch.setattr(recorder, 'status', IterationStatus.ERROR)
    common_config, remainder = configs
    common_config.models_to_run = [ModelType.MAGIC]

    with pytest.raises(RuntimeError, match='Solve failed'):
        standalone.run_models(common_config, remainder)

    assert recorder.calls == ['build_model', 'solve_model']
