"""main.py for Bluesky Prototype."""

# Import packages
import logging
import sys
import types
from pathlib import Path
from warnings import deprecated

# Import python modules
from cnems.common.common_config import parse_config_file
from cnems.common.model_sequencer import IterationStatus
from cnems.common.models_modes import RunMode
from cnems.common.utilities import get_args
from cnems.definitions import PROJECT_ROOT
from cnems.drivers.rps_feasibility import run_rps_feasibility
from cnems.drivers.standalone import run_standalone
from cnems.drivers.standalone_myopic import StandaloneMyopicDriver
from cnems.integrator.gauss_seidel.gs_iterator import GaussSeidelIterator
from cnems.integrator.iteration_plot import plot_objectives
from cnems.integrator.iterative_sequencer import RunStatus
from cnems.integrator.jacobi.jacobi_iterator import JacobiIterator

logger = logging.getLogger(__name__)

# TEMP:  plot the objectives by iteration after an integrated run (plt.show() blocks until closed)
PLOT_OBJECTIVES = False  # <--- temporary resting place.  Will eventually move to config or CLA.

EXIT_CODES: dict[IterationStatus | RunStatus, int] = {
    IterationStatus.BEST: 0,
    IterationStatus.USABLE: 0,
    IterationStatus.ERROR: 1,
    IterationStatus.PENALTY: 3,
    RunStatus.CONVERGED: 0,
    RunStatus.ERROR: 1,
    RunStatus.ITERATION_LIMIT: 2,
    RunStatus.UNKNOWN: 2,
}
_RANK: dict[int, int] = {1: 3, 2: 2, 3: 1, 0: 0}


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


def main(config_path: Path, debug: bool = False) -> int:
    """Run the models as set in the config file, dispatching on its run mode.

    Parameters
    ----------
    config_path : Path
        The run config file (TOML or JSON) with a ``[common]`` section plus model sections.
    debug : bool, optional
        Debug mode; currently only sets the standalone run log to DEBUG.  False by default.

    Returns
    -------
    int
        Exit code: 0 (success), 1 (error), 2 (unconverged), or 3 (penalty).
    """
    common_config, remainder = parse_config_file(config_path)
    # only an iterative run reports a run status
    run_status: RunStatus | None = None
    codes: list[int] = []

    match common_config.mode:
        # each run mode claims the output folder and sets up its own logging
        case RunMode.STANDALONE:
            codes = [EXIT_CODES[s] for s in run_standalone(common_config, remainder, debug=debug)]
        case RunMode.STANDALONE_MYOPIC:
            statuses = StandaloneMyopicDriver().run(common_config, remainder, debug=debug)
            codes = [EXIT_CODES[s] for s in statuses]
        case RunMode.RPS_FEASIBILITY:
            run_rps_feasibility(common_config, remainder, debug=debug)
        case RunMode.INTEGRATED_JACOBI:
            run_status, results = JacobiIterator().run(common_config, remainder)
            if PLOT_OBJECTIVES:
                plot_objectives(results)
        case RunMode.INTEGRATED_GS:
            run_status, results = GaussSeidelIterator().run(common_config, remainder)
            if PLOT_OBJECTIVES:
                plot_objectives(results)

    finish_msg = 'Finished.' + (f'  Run status: {run_status.name}' if run_status else '')
    logger.info(finish_msg)
    print(finish_msg)
    return EXIT_CODES[run_status] if run_status else max(codes, key=_RANK.__getitem__, default=0)


def cli() -> None:
    """Command-line entry point (``cnems`` / ``python -m cnems``).

    Runs the config given on the command line, or with none given, the default electricity
    configs under ``run_configs/``.
    """
    args = get_args()
    if args.config_path:
        exit_code = main(config_path=args.config_path, debug=args.debug)
    else:
        # no config given:  run a default and default + exchange model to enable viewing of
        # results, plus the reduced string-named input set (input/electricity_light) with exchange
        exit_code = 0
        for name in (
            'basic_elec_config',
            'exchange_elec_config',
            'reduced_elec_config',
        ):
            rc = main(config_path=PROJECT_ROOT / 'run_configs' / f'{name}.toml', debug=args.debug)
            exit_code = max(exit_code, rc, key=_RANK.__getitem__)
    sys.exit(exit_code)


if __name__ == '__main__':
    cli()
