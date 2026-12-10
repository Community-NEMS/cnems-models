"""
Created as part of the C-NEMS Project.

Written by:  J. F. Hyink
Written with:  Claude Opus 5.5 (Anthropic)
Contact:  jeff@westernspark.us
Created on:  12/9/26

Output folder and run log setup shared by the executors that run in a single process.
"""

import logging

from cnems.common.common_config import CommonConfig
from cnems.common.log_setup import setup_control_loop_logging

logger = logging.getLogger(__name__)


def start_run_log(
    common_config: CommonConfig, debug: bool = False, discounts: bool = False
) -> None:
    """Claim the scenario output folder, log the run to its ``run.log``, and record the run setup.

    The run solves in this process with no per-model scenario log, so ``run.log`` is the complete
    record, solver output included.  Nothing is streamed to the console except by pyomo's own
    stdout handler, which echoes its INFO records (solver output).

    Parameters
    ----------
    common_config : CommonConfig
        Common run configuration, not yet holding an output folder.
    debug : bool, optional
        Log at DEBUG rather than INFO.  False by default.
    discounts : bool, optional
        Whether the run discounts costs, which adds the discount base year to the years line.
        False by default.
    """
    common_config.make_scenario_dir()
    setup_control_loop_logging(
        common_config.output_folder / 'run.log', level=logging.DEBUG if debug else logging.INFO
    )
    logger.info('Starting Logging')
    logger.info(f'Model running in: {common_config.mode} mode')
    logger.info(
        f'Years: {common_config.summary_years}'
        + (
            f' aggregated from start year {common_config.aggregate_start_year}'
            if common_config.aggregate_years
            else ''
        )
        + (f'; costs discounted to {common_config.discount_base_year}' if discounts else '')
    )
