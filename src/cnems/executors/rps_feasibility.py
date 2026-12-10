"""
Created as part of the C-NEMS Project.

Written by:  J. F. Hyink
Written with:  Claude Opus 5.5 (Anthropic)
Contact:  jeff@westernspark.us
Created on:  12/9/26

The RPS feasibility run mode:  load the electricity data and write its RPS feasibility report,
without building or solving the model.
"""

import logging
from pathlib import Path
from typing import Any

from cnems.common.common_config import CommonConfig
from cnems.common.models_modes import ModelType, resolve_models_to_run
from cnems.executors.run_log import start_run_log
from cnems.models.electricity.elec_config import ElecConfig
from cnems.models.electricity.rps_feasibility import (
    RPS_FEASIBILITY_FILE,
    rps_feasibility_report,
)
from cnems.models.electricity.sequencer import ElectricitySequencer

logger = logging.getLogger(__name__)


def run_rps_feasibility(
    common_config: CommonConfig, remainder: dict[str, Any], debug: bool = False
) -> Path:
    """Claim the output folder, start the run log, and write the RPS feasibility report.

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
    Path
        The report file; see :func:`write_rps_feasibility_report`.
    """
    start_run_log(common_config, debug=debug)
    return write_rps_feasibility_report(common_config, remainder)


def write_rps_feasibility_report(common_config: CommonConfig, remainder: dict[str, Any]) -> Path:
    """Load the electricity data and write its RPS feasibility report; nothing is solved.

    Validation runs non-strict, so a failed check is logged and the report is still written.
    Other models in ``models_to_run`` have no RPS check and are skipped (logged).

    Parameters
    ----------
    common_config : CommonConfig
        Common run configuration, with its scenario dir already claimed.
    remainder : dict
        The config file's sections other than ``[common]``.

    Returns
    -------
    Path
        The report file, ``RPS_FEASIBILITY_FILE`` in the scenario output folder.

    Raises
    ------
    ValueError
        If electricity is not in ``models_to_run``, its config section is missing, or it does
        not set ``rps_required``.
    """
    models = resolve_models_to_run(common_config.models_to_run)
    for model_type in models:
        if model_type is not ModelType.ELECTRICITY:
            logger.info('%s has no RPS feasibility check; skipped', model_type)
    if ModelType.ELECTRICITY not in models:
        msg = 'rps_feasibility mode needs electricity in models_to_run'
        logger.error(msg)
        raise ValueError(msg)
    if 'elec_config' not in remainder:
        msg = 'rps_feasibility mode needs an [elec_config] section'
        logger.error(msg)
        raise ValueError(msg)
    elec_config = ElecConfig(**remainder['elec_config'])
    if not elec_config.rps_required:
        msg = 'rps_feasibility mode needs rps_required = true in [elec_config]'
        logger.error(msg)
        raise ValueError(msg)

    model_sets, param_data = ElectricitySequencer().load_data(
        common_config, elec_config, strict=False
    )
    report = rps_feasibility_report(model_sets, param_data)
    path = common_config.output_folder / RPS_FEASIBILITY_FILE
    path.write_text(report.text, encoding='utf-8')
    logger.info('RPS feasibility report written to %s:  %s', path, report.summary())
    return path
