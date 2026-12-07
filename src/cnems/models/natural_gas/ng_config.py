"""
Created as part of C-NEMS Project.

Written by:  J. F. Hyink
Contact:  jeff@westernspark.us
Created on:  8/14/26
"""

import tomllib
from logging import getLogger
from pathlib import Path

from pydantic import Field, ValidationError, model_validator

from cnems.common.common_config import ModelConfig
from cnems.definitions import PROJECT_ROOT
from cnems.models.natural_gas.formulations import FORMULATIONS

logger = getLogger(__name__)


class LinearExpansionConfig(ModelConfig):
    """Prices for a dispatchable supply block with a fixed Q0 on the existing curve."""

    capacity_cost_per_mmbtu: float = Field(ge=0, allow_inf_nan=False)
    operating_cost_per_mmbtu: float = Field(ge=0, allow_inf_nan=False)


class NGConfig(ModelConfig):
    """Settings from the ``[natural_gas]`` TOML section, controlling the Natural Gas model."""

    input_path: Path
    region_filter: list[str] | None = None
    capacity_formulation: str | None = Field(
        default=None,
        description='Supply formulation. Older configs select it by their price inputs.',
    )
    qshift_cost_per_mmbtu: float | None = Field(
        default=None,
        ge=0,
        allow_inf_nan=False,
        description='Annualized cost per MMBtu of added annual capacity in the Qshift formulation.',
    )
    linear_expansion: LinearExpansionConfig | None = None
    discount_fixed_q0: bool = Field(
        default=False,
        description='Apply the expansion models’ period weights and discounting to a no-build run.',
    )

    @property
    def selected_formulation(self) -> str:
        """Resolve the explicit switch, or infer the mode for a legacy configuration."""
        if self.capacity_formulation is not None:
            return self.capacity_formulation
        if self.linear_expansion is not None:
            return 'linear'
        return 'qshift' if self.qshift_cost_per_mmbtu is not None else 'fixed_q0'

    @model_validator(mode='after')
    def check_expansion_choice(self) -> NGConfig:
        """Require prices for the selected version and allow other versions' trial prices."""
        if (
            self.capacity_formulation is None
            and self.linear_expansion is not None
            and self.qshift_cost_per_mmbtu is not None
        ):
            raise ValueError(
                'Choose either linear_expansion or qshift_cost_per_mmbtu, '
                'or set capacity_formulation.'
            )
        mode = self.selected_formulation
        if mode not in FORMULATIONS:
            raise ValueError(
                f'Unknown capacity_formulation {mode!r}. Choose from {", ".join(FORMULATIONS)}.'
            )
        if mode == 'qshift' and self.qshift_cost_per_mmbtu is None:
            raise ValueError('Qshift requires qshift_cost_per_mmbtu.')
        if mode == 'linear' and self.linear_expansion is None:
            raise ValueError('Linear expansion requires [natural_gas.linear_expansion] prices.')
        return self

    @model_validator(mode='after')
    def check_paths(self):
        """Resolve ``input_path`` against PROJECT_ROOT and check that it is a directory."""
        self.input_path = PROJECT_ROOT / self.input_path
        if not self.input_path.is_dir():
            raise ValueError(f'Input path {self.input_path} is not a directory')
        return self

    @classmethod
    def from_toml(cls, path: Path) -> NGConfig:
        """Parse the ``[natural_gas]`` section of ``path`` into an ``NGConfig``."""
        with open(path, 'rb') as f:
            data = tomllib.load(f)
        try:
            config = NGConfig(**data['natural_gas'])
        except KeyError:
            logger.error('[natural_gas] section not found in %s', path)
            raise
        except ValidationError as e:
            for error in e.errors():
                # TODO:  This could be prettier in output
                logger.error(error)
            raise
        logger.info(f'Created NGConfig object from TOML file: {path}')
        return config


# some simple testing...
if __name__ == '__main__':
    try:
        config = NGConfig.from_toml(Path(PROJECT_ROOT / 'run_configs/basic_ng_config.toml'))
    except ValidationError as e:
        print([t['msg'] for t in e.errors()])
        raise
    print(config)
    print(config.model_dump_json())
    config_other = NGConfig.model_validate(config.model_dump(mode='json'))
    print(config_other)
    print(f'configs compare equally: {config == config_other}')
