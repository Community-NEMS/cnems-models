"""
Created as part of the C-NEMS Project.

Written by:  J. F. Hyink
Written with:  Claude Opus 5 (Anthropic)
Contact:  jeff@westernspark.us
Created on:  9/18/26

Session-wide test fixtures.
"""

from pathlib import Path

import pytest

from cnems.common.common_config import CommonConfig


@pytest.fixture(autouse=True)
def redirect_run_output(tmp_path, monkeypatch):
    """Send every config parsed from a TOML to a per-test output directory.

    The test config files declare ``output_path='output'``, which resolves to the repo's real
    output root: a solving test that postprocesses would otherwise write its results into the
    same ``output/<scenario>/`` directory a production run uses, mixing test artifacts with real
    results. Patching the parse (rather than a fixture) covers the tests that call
    :meth:`CommonConfig.from_toml` directly as well as those that take the config fixtures.  A
    ``database_path`` resolved under the repo's output root follows the redirect.
    """
    original = CommonConfig.from_toml

    def from_toml(cls, path: Path) -> tuple[CommonConfig, dict]:
        config, remainder = original(path)
        repo_output, config.output_path = config.output_path, tmp_path / 'output'
        if config.database_path.is_relative_to(repo_output):
            config.database_path = config.output_path / config.database_path.relative_to(
                repo_output
            )
        return config, remainder

    monkeypatch.setattr(CommonConfig, 'from_toml', classmethod(from_toml))
