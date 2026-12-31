"""
Created as part of the C-NEMS Project.

Written by:  J. F. Hyink
Written with:  Claude Opus 5.5 (Anthropic)
Contact:  jeff@westernspark.us
Created on:  12/9/26

Tests for the model registry (``cnems.models.registry``).
"""

from pathlib import Path

import pytest

from cnems.common.common_config import CommonConfig
from cnems.common.model_sequencer import ModelSequencer
from cnems.common.models_modes import ModelType
from cnems.models.registry import REGISTRY, build_model_config, build_model_configs


def test_every_model_registered() -> None:
    """Every concrete model type has an entry, each with a sequencer and a distinct section.

    The magic network's names are left out:  only its tests register them.
    """
    network = {ModelType.MAGIC_DEMAND, ModelType.MAGIC_PRICE, ModelType.MAGIC_SUPPLY}
    assert set(REGISTRY) == set(ModelType) - {ModelType.ALL} - network
    for entry in REGISTRY.values():
        assert issubclass(entry.sequencer_class, ModelSequencer)
    sections = [entry.section for entry in REGISTRY.values()]
    assert len(set(sections)) == len(sections)


def test_missing_required_section_raises() -> None:
    """A required section that is absent fails, naming the section."""
    with pytest.raises(ValueError, match=r'\[natural_gas\]'):
        build_model_config(ModelType.NATURAL_GAS, {})


def test_optional_section_defaults() -> None:
    """An optional section that is absent builds its config from defaults."""
    entry = REGISTRY[ModelType.MAGIC]
    assert entry.optional
    assert isinstance(build_model_config(ModelType.MAGIC, {}), entry.config_class)


def test_unregistered_model_raises() -> None:
    """``ALL`` is not a model and has no entry."""
    with pytest.raises(ValueError, match='No model registered'):
        build_model_config(ModelType.ALL, {})


def test_configs_keep_order() -> None:
    """Configs come back in the order the models were given."""
    _, remainder = CommonConfig.from_toml(
        Path(__file__).parent / 'electric' / 'basic_elec_config.toml'
    )
    order = [ModelType.MAGIC, ModelType.ELECTRICITY]
    assert list(build_model_configs(order, remainder)) == order
