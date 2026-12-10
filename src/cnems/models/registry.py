"""
Created as part of the C-NEMS Project.

Written by:  J. F. Hyink
Written with:  Claude Opus 5.5 (Anthropic)
Contact:  jeff@westernspark.us
Created on:  12/9/26

The models a run can select:  each model's run-config section, config class, and sequencer, and
the build of the selected models' configs from a run config.  Run modes look models up here; the
models never import it.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from cnems.common.common_config import ModelConfig
from cnems.common.integrated_model_sequencer import IntegratedModelSequencer
from cnems.common.models_modes import ModelType
from cnems.models.electricity.elec_config import ElecConfig
from cnems.models.electricity.sequencer import ElectricitySequencer
from cnems.models.magic.magic_model import MagicConfig, MagicSequencer
from cnems.models.magic_hsm.magic_hsm_model import MagicHSMConfig, MagicHSMSequencer
from cnems.models.natural_gas.ng_config import NGConfig
from cnems.models.natural_gas.sequencer import NGSequencer


@dataclass(frozen=True)
class ModelEntry:
    """How a run finds, configures, and sequences one model.

    Attributes
    ----------
    section : str
        The model's section in the run config, e.g. ``elec_config``.
    config_class : type of ModelConfig
        Built from that section.
    sequencer_class : type of IntegratedModelSequencer
        Called with the run's ``ExchangeSpec`` (or nothing, for a standalone run).
    optional : bool
        Whether the section may be omitted, in which case the config is built from defaults.
    """

    section: str
    config_class: type[ModelConfig]
    sequencer_class: type[IntegratedModelSequencer[Any, Any, Any]]
    optional: bool = False


REGISTRY: dict[ModelType, ModelEntry] = {
    ModelType.ELECTRICITY: ModelEntry('elec_config', ElecConfig, ElectricitySequencer),
    ModelType.NATURAL_GAS: ModelEntry('natural_gas', NGConfig, NGSequencer),
    ModelType.MAGIC: ModelEntry('magic_config', MagicConfig, MagicSequencer, optional=True),
    ModelType.MAGIC_HSM: ModelEntry('magic_hsm', MagicHSMConfig, MagicHSMSequencer),
}


def build_model_config(model: ModelType, remainder: Mapping[str, Any]) -> ModelConfig:
    """Build one model's config from its section of the run config.

    Parameters
    ----------
    model : ModelType
        A model in :data:`REGISTRY`.
    remainder : Mapping
        The run config's sections other than ``[common]``.

    Returns
    -------
    ModelConfig
        The model's config, from defaults if its section is optional and absent.

    Raises
    ------
    ValueError
        If ``model`` is not in :data:`REGISTRY`, or its required section is missing.
    pydantic.ValidationError
        If the section does not validate.
    """
    if model not in REGISTRY:
        raise ValueError(f'No model registered for {model.value!r}')
    entry = REGISTRY[model]
    if entry.section not in remainder and not entry.optional:
        raise ValueError(f'{model.value!r} needs a [{entry.section}] section in the config')
    return entry.config_class(**remainder.get(entry.section, {}))


def build_model_configs(
    models: Iterable[ModelType], remainder: Mapping[str, Any]
) -> dict[ModelType, ModelConfig]:
    """Build the config of each model, stopping at the first that fails.

    Parameters
    ----------
    models : Iterable of ModelType
        The selected models, in the order the result should keep.
    remainder : Mapping
        The run config's sections other than ``[common]``.

    Returns
    -------
    dict of ModelType to ModelConfig
        One config per model, in ``models`` order.

    Raises
    ------
    ValueError, pydantic.ValidationError
        As :func:`build_model_config`.
    """
    return {model: build_model_config(model, remainder) for model in models}
