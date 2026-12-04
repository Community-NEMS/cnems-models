"""main.py for Bluesky Prototype."""

# Import packages
import logging
import types
from pathlib import Path
from typing import Any
from warnings import deprecated

from pydantic import ValidationError

# Import python modules
from cnems.common.common_config import CommonConfig, ModelConfig, parse_config_file
from cnems.common.integrated_model_sequencer import (
    IntegratedModelSequencer,
    IterationStatus,
)
from cnems.common.iterative_sequencer import RunStatus
from cnems.common.log_setup import setup_control_loop_logging
from cnems.common.models_modes import ModelType, RunMode, resolve_models_to_run
from cnems.common.utilities import get_args
from cnems.definitions import PROJECT_ROOT
from cnems.integrator.gauss_seidel.gs_iterator import GaussSeidelIterator
from cnems.integrator.iteration_plot import plot_objectives
from cnems.integrator.jacobi.jacobi_iterator import JacobiIterator
from cnems.models.electricity.elec_config import ElecConfig
from cnems.models.electricity.rps_feasibility import (
    RPS_FEASIBILITY_FILE,
    rps_feasibility_report,
)
from cnems.models.electricity.sequencer import ElectricitySequencer
from cnems.models.magic.magic_model import MagicConfig, MagicSequencer
from cnems.models.magic_hsm.magic_hsm_model import MagicHSMConfig, MagicHSMSequencer
from cnems.models.natural_gas.ng_config import NGConfig
from cnems.models.natural_gas.sequencer import NGSequencer

logger = logging.getLogger(__name__)

# TEMP:  plot the objectives by iteration after an integrated run (plt.show() blocks until closed)
PLOT_OBJECTIVES = False  # <--- temporary resting place.  Will eventually move to config or CLA.


@deprecated('needs reconfig if preserved')
def app_main(selected_mode):
    """Main run through the bsky gui app.

    Parameters
    ----------
    selected_mode : str
        selected mode to run model
    """
    app_args = types.SimpleNamespace()
    app_args.op_mode = selected_mode
    app_args.debug = False

    # main(app_settings)


def main(config_path: Path, debug: bool = False) -> None:
    """Run the models as set in the config file, dispatching on its run mode.

    Parameters
    ----------
    config_path : Path
        The run config file (TOML or JSON) with a ``[common]`` section plus model sections.
    debug : bool, optional
        Debug mode; currently only sets the standalone run log to DEBUG.  False by default.
    """
    common_config, remainder = parse_config_file(config_path)
    # only an iterative run reports a run status
    run_status: RunStatus | None = None

    match common_config.mode:
        case RunMode.STANDALONE | RunMode.RPS_FEASIBILITY:
            # Claim a fresh scenario output dir, then establish the logger in it.  Standalone runs
            # solve in this process with no per-model scenario log, so the run log is the
            # complete record -- solver output included.  Nothing is streamed to the console
            # except by pyomo's own stdout handler, which echoes its INFO records (solver output).
            # The RPS feasibility run is set up the same way, but only loads data and reports.
            common_config.make_scenario_dir()
            log_file = common_config.output_folder / 'run.log'
            setup_control_loop_logging(log_file, level=logging.DEBUG if debug else logging.INFO)

            logger.info('Starting Logging')
            logger.info(f'Model running in: {common_config.mode} mode')
            # only a standalone run that solves the electricity model discounts costs
            discounts = common_config.mode is RunMode.STANDALONE and bool(
                {ModelType.ELECTRICITY, ModelType.ALL} & set(common_config.models_to_run)
            )
            logger.info(
                f'Years: {common_config.summary_years}'
                + (
                    f' aggregated from start year {common_config.aggregate_start_year}'
                    if common_config.aggregate_years
                    else ''
                )
                + (f'; costs discounted to {common_config.discount_base_year}' if discounts else '')
            )
            if common_config.mode is RunMode.STANDALONE:
                _run_standalone(common_config, remainder)
            else:
                _run_rps_feasibility(common_config, remainder)
        case RunMode.INTEGRATED_JACOBI:
            # the iterator claims the output folder and sets up its own logging, so nothing is
            # logged here before it runs
            run_status, results = JacobiIterator().run(common_config, remainder)
            if PLOT_OBJECTIVES:
                plot_objectives(results)
        case RunMode.INTEGRATED_GS:
            # like Jacobi, the iterator claims the output folder and sets up its own logging
            run_status, results = GaussSeidelIterator().run(common_config, remainder)
            if PLOT_OBJECTIVES:
                plot_objectives(results)

    finish_msg = 'Finished.' + (f'  Run status: {run_status.name}' if run_status else '')
    logger.info(finish_msg)
    print(finish_msg)


def _run_standalone(common_config: CommonConfig, remainder: dict) -> None:
    """Build, solve, and postprocess each model in ``models_to_run``, one after another.

    ``ModelType.ALL`` expands to every production model; the test models (``NAMED_ONLY``)
    run only when named.  Every model's config is built before any model runs, so a missing or
    invalid config section fails the whole run up front, with each problem logged.

    Parameters
    ----------
    common_config : CommonConfig
        Common run configuration, with its scenario dir already claimed.
    remainder : dict
        The config file's sections other than ``[common]``.

    Raises
    ------
    ValueError
        If any selected model has a missing or invalid config section, or no standalone run.
    """
    runs: list[tuple[ModelType, ModelConfig, IntegratedModelSequencer[Any, Any, Any]]] = []
    failed: list[ModelType] = []
    for model_type in resolve_models_to_run(common_config.models_to_run):
        try:
            match model_type:
                case ModelType.ELECTRICITY:
                    runs.append(
                        (model_type, ElecConfig(**remainder['elec_config']), ElectricitySequencer())
                    )
                case ModelType.NATURAL_GAS:
                    runs.append((model_type, NGConfig(**remainder['natural_gas']), NGSequencer()))
                case ModelType.MAGIC:
                    runs.append(
                        (
                            model_type,
                            MagicConfig(**remainder.get('magic_config', {})),
                            MagicSequencer(),
                        )
                    )
                case ModelType.MAGIC_HSM:
                    runs.append(
                        (model_type, MagicHSMConfig(**remainder['magic_hsm']), MagicHSMSequencer())
                    )
                case _:
                    logger.error('No standalone run available for %s', model_type)
                    failed.append(model_type)
        except KeyError as e:
            logger.error('No config section %s found for %s', e, model_type)
            failed.append(model_type)
        except ValidationError as e:
            logger.error('Invalid config for %s:\n%s', model_type, e)
            failed.append(model_type)

    if failed:
        msg = f'Config problems for {[m.value for m in failed]}; no models were run'
        logger.error(msg)
        raise ValueError(msg)

    for model_type, model_config, sequencer in runs:
        logger.info('Running %s standalone', model_type)
        sequencer.build_model(common_config, model_config)
        _, status = sequencer.solve_model()
        if status is IterationStatus.ERROR:
            logger.error('%s: solve failed, no results written', model_type)
            continue
        logger.info('%s solved with status %s', model_type, status)
        if (obj_value := sequencer.get_objective_value()) is not None:
            logger.info('%s objective value: %0.2f', model_type, obj_value)
        sequencer.full_postprocess()


def _run_rps_feasibility(common_config: CommonConfig, remainder: dict) -> Path:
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


def cli() -> None:
    """Command-line entry point (``cnems`` / ``python -m cnems``).

    Runs the config given on the command line, or with none given, the default electricity
    configs under ``run_configs/``.
    """
    args = get_args()
    if args.config_path:
        main(config_path=args.config_path, debug=args.debug)
    else:
        # no config given:  run a default and default + exchange model to enable viewing of
        # results, plus the reduced string-named input set (input/electricity_light) with exchange
        for name in (
            'basic_elec_config',
            'exchange_elec_config',
            'reduced_elec_config',
        ):
            main(config_path=PROJECT_ROOT / 'run_configs' / f'{name}.toml', debug=args.debug)


if __name__ == '__main__':
    cli()
