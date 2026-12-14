"""
Created as part of the C-NEMS Project.

Written by:  J. F. Hyink
Written with:  Claude Opus 5.5 (Anthropic)
Contact:  jeff@westernspark.us
Created on:  10/9/26

Checks across the configs of the models in one integrated run.  Each model's config section and
class are in ``cnems.models.registry``.

"""

from collections.abc import Mapping

from cnems.common.common_config import ModelConfig
from cnems.common.models_modes import ModelType
from cnems.models.magic_hsm.magic_hsm_model import MagicHSMConfig
from cnems.models.natural_gas.constants import PRICE_DOLLAR_YEAR
from cnems.models.natural_gas.ng_config import NGConfig


def check_model_configs(configs: Mapping[ModelType, ModelConfig]) -> None:
    """Reject model configs that cannot run together.

    With the Magic HSM test model and C-NGMM:

    - C-NGMM takes no region filter:  Magic HSM sends every domestic gas region, and C-NGMM's
      reader requires its own regions.
    - Both read the same C-NGMM inputs:  at its reference price, Magic HSM's capacity is C-NGMM's
      Q0.
    - Magic HSM's reference price is in the dollar year of C-NGMM's prices.

    Parameters
    ----------
    configs : Mapping of ModelType to ModelConfig
        One config per selected model.

    Raises
    ------
    ValueError
        If Magic HSM and C-NGMM break a rule above.
    """
    hsm_config = configs.get(ModelType.MAGIC_HSM)
    ng_config = configs.get(ModelType.NATURAL_GAS)
    if not isinstance(hsm_config, MagicHSMConfig) or not isinstance(ng_config, NGConfig):
        return
    if ng_config.region_filter:
        raise ValueError(
            'Magic HSM sends every domestic gas region, so a run with Magic HSM takes no '
            f'[natural_gas] region_filter; got {ng_config.region_filter}'
        )
    if hsm_config.ng_input_path.resolve() != ng_config.input_path.resolve():
        raise ValueError(
            f'[magic_hsm] ng_input_path ({hsm_config.ng_input_path}) must be the folder C-NGMM '
            f'reads, [natural_gas] input_path ({ng_config.input_path})'
        )
    if hsm_config.reference_dollar_year != PRICE_DOLLAR_YEAR:
        raise ValueError(
            f'[magic_hsm] reference_dollar_year is {hsm_config.reference_dollar_year}, '
            f"but C-NGMM's prices are in {PRICE_DOLLAR_YEAR} dollars"
        )
