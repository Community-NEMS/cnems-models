"""
Created as part of the C-NEMS Project.

Written by:  J. F. Hyink
Written with:  Claude Opus 5.5 (Anthropic)
Contact:  jeff@westernspark.us
Created on:  12/9/26

The standalone run mode:  each model in ``models_to_run`` runs on its own, one after another,
through its sequencer's ``run``.
"""

import logging
from typing import Any

from pydantic import ValidationError

from cnems.common.common_config import CommonConfig, ModelConfig
from cnems.common.model_sequencer import IterationStatus
from cnems.common.models_modes import ModelType, resolve_models_to_run
from cnems.executors.run_log import start_run_log
from cnems.models.registry import REGISTRY, build_model_config

logger = logging.getLogger(__name__)


def run_standalone(
    common_config: CommonConfig, remainder: dict[str, Any], debug: bool = False
) -> list[IterationStatus]:
    """Claim the output folder, start the run log, and run each selected model on its own.

    Parameters
    ----------
    common_config : CommonConfig
        Common run configuration, not yet holding an output folder.
    remainder : dict
        The config file's sections other than ``[common]``.
    debug : bool, optional
        Log at DEBUG rather than INFO.  False by default.

    Returns
    -------
    list of IterationStatus
        Each selected model's solve status, in run order.
    """
    # only electricity discounts costs
    models = resolve_models_to_run(common_config.models_to_run)
    start_run_log(common_config, debug=debug, discounts=ModelType.ELECTRICITY in models)
    return run_models(common_config, remainder)


def run_models(common_config: CommonConfig, remainder: dict[str, Any]) -> list[IterationStatus]:
    """Build, solve, and postprocess each model in ``models_to_run``, one after another.

    ``ModelType.ALL`` expands to every production model; the development models (``DEV_MODELS``)
    run only when named.  Every model's config is built before any model runs, so a missing or
    invalid config section fails the whole run up front, with each problem logged.  A failed
    solve does not stop the other models; each model's status is returned at the end.

    Parameters
    ----------
    common_config : CommonConfig
        Common run configuration.
    remainder : dict
        The config file's sections other than ``[common]``.

    Returns
    -------
    list of IterationStatus
        Each selected model's solve status, in run order.

    Raises
    ------
    ValueError
        If any selected model is not registered or has a missing or invalid config section.
    """
    runs: list[tuple[ModelType, ModelConfig]] = []
    failed: list[ModelType] = []
    for model_type in resolve_models_to_run(common_config.models_to_run):
        try:
            runs.append((model_type, build_model_config(model_type, remainder)))
        # ValidationError is a ValueError, so it is caught first
        except ValidationError as e:
            logger.error('Invalid config for %s:\n%s', model_type, e)
            failed.append(model_type)
        except ValueError as e:
            logger.error('%s: %s', model_type, e)
            failed.append(model_type)

    if failed:
        msg = f'Config problems for {[m.value for m in failed]}; no models were run'
        logger.error(msg)
        raise ValueError(msg)

    statuses: list[IterationStatus] = []
    for model_type, model_config in runs:
        logger.info('Running %s standalone', model_type)
        status = REGISTRY[model_type].sequencer_class().run(common_config, model_config)
        statuses.append(status)

    return statuses
