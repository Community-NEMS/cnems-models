"""
Created as part of the C-NEMS Project.

Written by:  J. F. Hyink
Contact:  jeff@westernspark.us
Created on:  6/16/26
"""

import json
import re
import sys
import tomllib
from logging import getLogger
from pathlib import Path
from typing import Any

from pydantic import (
    BaseModel,
    Field,
    PrivateAttr,
    ValidationError,
    field_validator,
    model_validator,
)

from cnems.common.accounting.accounting_config import (
    DEFAULT_ACCOUNTING_CONFIG,
    AccountingConfig,
)
from cnems.common.models_modes import ModelType, RunMode
from cnems.common.myopics.myopic_config import MyopicConfig
from cnems.definitions import PROJECT_ROOT

logger = getLogger(__name__)


class ModelConfig(BaseModel):
    """A clear label for Model configurations."""


class CommonConfig(BaseModel):
    """Settings from the ``[common]`` TOML section that cut across all sectoral modules."""

    mode: RunMode
    models_to_run: list[ModelType]
    common_data_path: Path
    residential_data_path: Path
    output_path: Path
    # results database; a relative path resolves under ``output_path``
    database_path: Path = Path('cnems_db.sqlite')
    scenario_name: str
    temporal_resolution: str
    # first calendar year represented when years are aggregated; aggregation is on exactly when
    # this is given (see ``aggregate_years``).  Must precede the first summary year.
    aggregate_start_year: int | None = None
    summary_years: list[int]
    strict_validation: bool = True
    # accounting settings from the ``[common.accounting]`` table; all fields or none.  Each config
    # gets its own copy of the default so edits never reach ``DEFAULT_ACCOUNTING_CONFIG``.
    accounting: AccountingConfig = Field(
        default_factory=lambda: DEFAULT_ACCOUNTING_CONFIG.model_copy()
    )
    # myopic settings from the ``[common.myopic]`` table; required by the myopic run modes only
    myopic: MyopicConfig | None = None
    # the claimed ``<output_path>/<scenario_name>[_<n>]`` folder; set by ``make_scenario_dir``
    _output_folder: Path | None = PrivateAttr(default=None)

    @model_validator(mode='before')
    @classmethod
    def reject_aggregate_years(cls, data: Any) -> Any:
        """Reject the retired ``aggregate_years`` switch; aggregation is now determined."""
        if isinstance(data, dict) and 'aggregate_years' in data:
            msg = (
                'aggregate_years is no longer a setting:  years are aggregated when '
                'summary_years are not sequential, from aggregate_start_year.  Remove '
                'aggregate_years from the config.'
            )
            logger.error(msg)
            raise ValueError(msg)
        return data

    @field_validator('summary_years')
    @classmethod
    def check_summary_years(cls, summary_years: list[int]) -> list[int]:
        """Require at least one summary year, in ascending order without repeats."""
        if not summary_years:
            raise ValueError('summary_years must contain at least one year')
        if summary_years != sorted(set(summary_years)):
            raise ValueError(
                f'summary_years must be ascending without repeats, got {summary_years}'
            )
        return summary_years

    @model_validator(mode='after')
    def check_year_aggregation(self) -> CommonConfig:
        """Check ``aggregate_start_year`` against ``summary_years``.

        A given start year must precede the first summary year, since a start on or after it is
        ambiguous.  Summary years with gaps need a start year, since they are aggregated.
        """
        first = self.summary_years[0]
        if self.aggregate_start_year is not None and self.aggregate_start_year >= first:
            msg = (
                f'aggregate_start_year ({self.aggregate_start_year}) must precede the first '
                f'summary year ({first})'
            )
            logger.error(msg)
            raise ValueError(msg)
        gapped = self.summary_years[-1] - first + 1 != len(self.summary_years)
        if gapped and self.aggregate_start_year is None:
            msg = (
                f'summary_years {self.summary_years} are not sequential, so years are '
                'aggregated:  set aggregate_start_year (before the first summary year)'
            )
            logger.error(msg)
            raise ValueError(msg)
        return self

    @model_validator(mode='after')
    def check_myopic(self) -> CommonConfig:
        """Require ``[common.myopic]`` and at least two summary years in a myopic run mode."""
        if self.mode is RunMode.STANDALONE_MYOPIC:
            if self.myopic is None:
                msg = f'run mode {self.mode.value!r} requires a [common.myopic] table'
                logger.error(msg)
                raise ValueError(msg)
            if len(self.summary_years) < 2:
                msg = (
                    f'run mode {self.mode.value!r} needs at least two summary_years, got '
                    f'{self.summary_years}'
                )
                logger.error(msg)
                raise ValueError(msg)
        return self

    @property
    def aggregate_years(self) -> bool:
        """Whether years are aggregated.

        True when some calendar year from ``aggregate_start_year`` (or the first summary year)
        through the last summary year is not a summary year.  Validation makes that exactly
        when ``aggregate_start_year`` is given.
        """
        start = (
            self.summary_years[0]
            if self.aggregate_start_year is None
            else self.aggregate_start_year
        )
        return self.summary_years[-1] - start + 1 != len(self.summary_years)

    @property
    def discount_base_year(self) -> int:
        """First calendar year represented; costs are discounted to its start.

        ``aggregate_start_year`` when years are aggregated, else the first summary year, so it
        never follows any year the model represents.
        """
        if self.aggregate_years and self.aggregate_start_year is not None:
            return self.aggregate_start_year
        return self.summary_years[0]

    @property
    def horizon_end_year(self) -> int:
        """Last calendar year represented; loan payments are costed through its end.

        The last summary year, since aggregation maps each block onto its last year.  Like
        :attr:`discount_base_year`, it is fixed for the run, myopic windows included.
        """
        return self.summary_years[-1]

    @model_validator(mode='after')
    def check_paths(self):
        """Resolve the common-data/output/residential paths against PROJECT_ROOT.

        The output and residential paths are also checked for usability; ``common_data_path`` is
        not, since some models (e.g. natural gas) carry a placeholder that does not exist.  A
        relative ``database_path`` is resolved under the output path; an absolute one is kept.
        """
        # TODO:  remove the assumption here that the path is relative to project root
        self.common_data_path = PROJECT_ROOT / self.common_data_path
        self.output_path = PROJECT_ROOT / self.output_path
        # the output root is not tracked in git, so create it on demand (fresh clones/CI)
        try:
            self.output_path.mkdir(parents=True, exist_ok=True)
        except OSError as e:  # includes FileExistsError when the path is a non-directory
            raise ValueError(
                f'Output path {self.output_path} is not a usable directory: {e}'
            ) from e
        self.database_path = self.output_path / self.database_path
        self.residential_data_path = PROJECT_ROOT / self.residential_data_path
        if not self.residential_data_path.is_dir():
            raise ValueError(
                f'Residential data path {self.residential_data_path} is not a directory'
            )
        return self

    # TODO: Look at making this a field validator instead of model validator
    @model_validator(mode='after')
    def check_scenario_name(self):
        """Require a scenario name of 4+ alphanumeric/underscore characters."""
        if len(self.scenario_name) < 4:
            raise ValueError('scenario_name must be at least 4 characters long')
        if not re.match(r'^[a-zA-Z0-9_]+$', self.scenario_name):
            raise ValueError(
                'scenario_name must contain only alphanumeric characters and underscores'
            )
        return self

    # TODO:  Resolve / combine this with the output path checking above
    @model_validator(mode='after')
    def check_output_path_exists(self):
        """Require the (resolved) ``output_path`` to be an existing directory.

        Only the base output path is checked; the per-scenario subdirectory is not created or
        inspected here -- see :meth:`make_scenario_dir`.
        """
        if not self.output_path.is_dir():
            raise ValueError(f'Output path {self.output_path} is not a directory')
        return self

    @property
    def output_folder(self) -> Path:
        """Scenario output folder for this run, as claimed by :meth:`make_scenario_dir`.

        Writers (e.g. ``full_postprocess``) should save beneath this rather than joining
        ``output_path`` and ``scenario_name``, since the folder may carry a ``_<n>`` suffix.

        Raises
        ------
        RuntimeError
            If :meth:`make_scenario_dir` has not been called on this config.
        """
        if self._output_folder is None:
            raise RuntimeError(
                f'Output folder for scenario {self.scenario_name!r} has not been created; '
                'call make_scenario_dir() on the config first.'
            )
        return self._output_folder

    @property
    def has_output_folder(self) -> bool:
        """Whether :meth:`make_scenario_dir` has claimed this config's output folder."""
        return self._output_folder is not None

    def make_scenario_dir(self) -> Path:
        """Claim an unused ``<output_path>/<scenario_name>`` folder, suffixing it if taken.

        Results are written per-variable into the scenario folder, and the exporters overwrite
        only the files they produce -- they never clear the directory. Reusing a folder therefore
        mixes fresh results with stale files left by an earlier run under different switches.
        Redirecting to a new folder keeps each run's output self-consistent and leaves prior runs
        intact.

        Each candidate (``<scenario_name>``, then ``<scenario_name>_1``, ``_2``, ...) is claimed
        with a plain ``mkdir``, which fails if the path exists, so concurrent runs sharing a
        scenario name can never select the same folder. The claimed folder is stored in
        ``_output_folder`` (see :attr:`output_folder`); ``scenario_name`` is never modified.

        Returns
        -------
        Path
            The newly created scenario folder.

        Raises
        ------
        RuntimeError
            If this config has already claimed an output folder.
        """
        if self._output_folder is not None:
            raise RuntimeError(
                f'Output folder already created for this config at {self._output_folder}; '
                'make_scenario_dir() should be called once per run.'
            )
        suffix = 0
        while True:
            candidate = f'{self.scenario_name}_{suffix}' if suffix else self.scenario_name
            folder = self.output_path / candidate
            try:
                # parents=True tolerates an output_path reassigned after validation; the leaf
                # still raises FileExistsError, so the claim stays atomic
                folder.mkdir(parents=True)
            except FileExistsError:
                suffix += 1
                continue
            if suffix:
                # stderr, not the log:  no run log exists yet, so a record here would land in
                # the previous run's log (or nowhere) rather than this run's
                print(
                    f'Output folder for scenario {self.scenario_name!r} already exists; writing '
                    f'to {folder} instead.',
                    file=sys.stderr,
                )
            self._output_folder = folder
            return folder

    @classmethod
    def from_toml(cls, path: Path) -> tuple[CommonConfig, dict]:
        """Parse the ``[common]`` section of ``path``, returning it and the remaining sections."""
        with open(path, 'rb') as f:
            data = tomllib.load(f)
        try:
            config = CommonConfig(**data.pop('common'))
        except KeyError:
            logger.error('[common] section not found in TOML')
            raise
        except ValidationError as e:
            for error in e.errors():
                logger.error(error)
            raise
        return config, data


def parse_config_file(path_to_config: Path) -> tuple[CommonConfig, dict]:
    """
    Parse a config file on the path given.

    Renders the "common" config and retains the remainder for subsequent parsing as needed by
    individual modules. Supports both TOML (`.toml`) and JSON (`.json`) sources; JSON is used by
    the GUI's config editor, which persists edited configs as a single combined JSON file.

    Parameters
    ----------
    path_to_config : Path
        Path to the top-level config file, either TOML or JSON.

    Returns
    -------
    tuple[CommonConfig, dict]
        The parsed common config and the remaining (unparsed) sections.
    """
    if path_to_config.suffix == '.json':
        with open(path_to_config) as f:
            data = json.load(f)
        try:
            common_config = CommonConfig.model_validate(data.pop('common'))
        except KeyError:
            logger.error('"common" section not found in JSON config')
            raise
        except ValidationError as e:
            for error in e.errors():
                logger.error(error)
            raise
        return common_config, data

    common_config, remainder = CommonConfig.from_toml(path_to_config)

    return common_config, remainder
