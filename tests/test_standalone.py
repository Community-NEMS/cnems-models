"""
Created as part of the C-NEMS Project.

Written by:  J. F. Hyink
Written with:  Claude Opus 5.5 (Anthropic)
Contact:  jeff@westernspark.us
Created on:  9/29/26

Tests for the standalone driver (``cnems.drivers.standalone``) and the sequencer's ``run``.
"""

import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any, ClassVar

import pytest

from cnems import main as app
from cnems.common.common_config import CommonConfig
from cnems.common.model_sequencer import IterationStatus
from cnems.common.models_modes import ModelType, RunMode
from cnems.drivers import standalone
from cnems.integrator.iterative_sequencer import RunStatus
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
    """Check that ``ERROR`` skips postprocessing while ``PENALTY`` still postprocesses."""
    monkeypatch.setattr(recorder, 'status', IterationStatus.ERROR)
    common_config, remainder = configs
    common_config.models_to_run = [ModelType.MAGIC]

    assert standalone.run_models(common_config, remainder) == [IterationStatus.ERROR]
    assert recorder.calls == ['build_model', 'solve_model']
    recorder.calls.clear()
    monkeypatch.setattr(recorder, 'status', IterationStatus.PENALTY)
    assert standalone.run_models(common_config, remainder) == [IterationStatus.PENALTY]
    assert recorder.calls == ['build_model', 'solve_model', 'full_postprocess']


@pytest.mark.parametrize(
    ('mode', 'outcome', 'expected'),
    [
        (RunMode.STANDALONE, [IterationStatus.BEST, IterationStatus.USABLE], 0),
        (RunMode.STANDALONE, [IterationStatus.USABLE, IterationStatus.PENALTY], 3),
        (RunMode.STANDALONE, [IterationStatus.PENALTY, IterationStatus.ERROR], 1),
        (RunMode.STANDALONE_MYOPIC, [IterationStatus.BEST, IterationStatus.USABLE], 0),
        (RunMode.STANDALONE_MYOPIC, [IterationStatus.BEST, IterationStatus.PENALTY], 3),
        (RunMode.RPS_FEASIBILITY, None, 0),
        (RunMode.INTEGRATED_JACOBI, RunStatus.CONVERGED, 0),
        (RunMode.INTEGRATED_JACOBI, RunStatus.ERROR, 1),
        (RunMode.INTEGRATED_JACOBI, RunStatus.ITERATION_LIMIT, 2),
        (RunMode.INTEGRATED_GS, RunStatus.UNKNOWN, 2),
    ],
)
def test_cli_exit_codes(
    mode: RunMode, outcome: Any, expected: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Exit with the mapped code for every run mode and status."""
    it = SimpleNamespace(run=lambda *a: (outcome, {}))
    monkeypatch.setattr(app, 'parse_config_file', lambda _: (SimpleNamespace(mode=mode), {}))
    monkeypatch.setattr(app, 'run_standalone', lambda *a, **kw: outcome)
    monkeypatch.setattr(
        app, 'StandaloneMyopicDriver', lambda: SimpleNamespace(run=lambda *a, **kw: outcome)
    )
    monkeypatch.setattr(app, 'run_rps_feasibility', lambda *a, **kw: Path())
    monkeypatch.setattr(app, 'JacobiIterator', lambda: it)
    monkeypatch.setattr(app, 'GaussSeidelIterator', lambda: it)
    monkeypatch.setattr(sys, 'argv', ['cnems', 'cfg.toml'])
    with pytest.raises(SystemExit) as exc:
        app.cli()
    assert exc.value.code == expected


@pytest.mark.parametrize(
    ('codes', 'expected'),
    [([0, 0, 0], 0), ([0, 3, 0], 3), ([3, 2, 0], 2), ([2, 1, 3], 1)],
)
def test_cli_default_severity(
    codes: list[int], expected: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Run all default configs with no argument and exit with the most severe code."""
    it = iter(codes)
    monkeypatch.setattr(app, 'main', lambda *a, **kw: next(it))
    monkeypatch.setattr(sys, 'argv', ['cnems'])
    with pytest.raises(SystemExit) as exc:
        app.cli()
    assert (exc.value.code, list(it)) == (expected, [])
