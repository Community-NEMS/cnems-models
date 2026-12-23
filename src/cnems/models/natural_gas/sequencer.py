"""
Created as part of the C-NEMS Project.

Written by:  J. F. Hyink
Contact:  jeff@westernspark.us
Created on:  8/14/26
"""

import logging
import sys
from collections.abc import Collection, Sequence
from typing import Any

from pyomo.common.numeric_types import value
from pyomo.opt import SolverFactory, check_optimal_termination

from cnems.common.common_config import CommonConfig, parse_config_file
from cnems.common.database.table_names import NG_TABLE_NAME
from cnems.common.log_setup import setup_control_loop_logging
from cnems.common.model_sequencer import IterationStatus
from cnems.common.models_modes import ModelType
from cnems.common.myopics.myopic_index import MyopicIndex
from cnems.common.myopics.myopic_sequencer import MyopicModelSequencer
from cnems.common.update_package import ExchangeSpec, UpdatePackage
from cnems.definitions import PROJECT_ROOT
from cnems.models.natural_gas.constants import UNSERVED_PENALTY_TOL
from cnems.models.natural_gas.data import NGData, load_all
from cnems.models.natural_gas.data_validation import validate_all
from cnems.models.natural_gas.ng_config import NGConfig
from cnems.models.natural_gas.ng_model import NGModel
from cnems.models.natural_gas.postprocessor import report
from cnems.models.natural_gas.update_reader import NGModelUpdateReader, NGUpdateReader
from cnems.models.natural_gas.update_writer import NGUpdateWriter

logger = logging.getLogger(__name__)

# the components each accepted myopic window writes through the ledger, with their index columns.
# Nothing carries into later windows:  no constraint or cost links one year to the next.
LEDGER_VARIABLES: dict[str, list[str]] = {
    'sstep': ['region', 'step', 'year'],
    'production_total': ['region', 'year'],
    'pipe_flow': ['origin', 'destination', 'year'],
    'lng_import': ['region', 'partner', 'year'],
    'lng_export_step': ['region', 'partner', 'seg', 'year'],
    'stor_inject': ['region', 'year'],
    'stor_withdraw': ['region', 'year'],
    'unserved': ['region', 'year'],
    'slack_demand': ['region', 'year'],
}
# the regional price (the demand-balance dual), written beside the components
PRICE_TABLE = NG_TABLE_NAME['gas_price']


class NGSequencer(MyopicModelSequencer[NGModel, NGConfig, NGData]):
    """Sequencer for Natural Gas models."""

    def __init__(self, exchange: ExchangeSpec | None = None):
        """Initialize the sequencer.

        Parameters
        ----------
        exchange : ExchangeSpec, optional
            The run's exchanges; this model's writer builds its share of them.  Omitted (a
            standalone run), the writer writes nothing.
        """
        super().__init__(exchange)
        self._ng_config: NGConfig | None = None
        # the solver for the current model and the name it was chosen under; see solve_model
        self._opt: Any = None
        self._solver_name: str | None = None
        self._reader = NGUpdateReader()
        self._model_reader = NGModelUpdateReader()
        self._writer = NGUpdateWriter(
            self._exchange.outbound_for(ModelType.NATURAL_GAS), self._exchange.crosswalks
        )

    @property
    def reader(self) -> NGUpdateReader:
        """Applies inbound packages to the loaded ``NGData``."""
        return self._reader

    @property
    def writer(self) -> NGUpdateWriter:
        """Writes the gas-price package for the electricity model."""
        return self._writer

    def build_model(
        self,
        common_config: CommonConfig,
        model_config: NGConfig,
        update_packages: Sequence[UpdatePackage] | None = None,
        **kwargs,
    ) -> NGModel:
        """Build the Natural Gas Market Model.

        Parameters
        ----------
        common_config : CommonConfig
            The ``[common]`` settings.  Only ``mode`` and ``summary_years`` are read.
        model_config : NGConfig
            The ``[natural_gas]`` settings.
        update_packages : Sequence[UpdatePackage], optional
            Inbound data updates, applied to the loaded data (via
            :class:`NGUpdateReader`) before the model is
            built.  A package type with no registered handler raises.  A package that
            supersedes a demand sector (``update_reader.SECTOR_SUPERSEDED_BY``) also gates off that
            sector's growth projection in ``load_all``.

        Returns
        -------
        NGModel
            The built (unsolved) model, also retained on the sequencer.

        Raises
        ------
        NotImplementedError
            If an update package has no registered handler in ``data.py``.
        DataValidationError
            If the loaded data fails ``data_validation.validate_all`` and
            ``common_config.strict_validation`` is set.
        """
        data = self.load_data(common_config, model_config, update_packages)
        return self.build_from_data(data)

    def load_data(
        self,
        common_config: CommonConfig,
        model_config: NGConfig,
        update_packages: Sequence[UpdatePackage] | None = None,
        window_years: Collection[int] | None = None,
    ) -> NGData:
        """Load the input data, apply the update packages, and validate the result.

        Retains the configs, as :meth:`build_model` does.

        Parameters
        ----------
        common_config : CommonConfig
            The ``[common]`` settings.
        model_config : NGConfig
            The ``[natural_gas]`` settings.
        update_packages : Sequence[UpdatePackage], optional
            Inbound data updates; see :meth:`build_model`.
        window_years : Collection[int], optional
            A myopic window:  load only these summary years.  All of them by default.

        Returns
        -------
        NGData
            The loaded, updated and validated data.

        Raises
        ------
        NotImplementedError
            If an update package has no registered handler.
        DataValidationError
            If the data fails validation and ``common_config.strict_validation`` is set.
        """
        self._common_config = common_config
        self._ng_config = model_config
        update_packages = list(update_packages or [])
        data = load_all(
            common_config=common_config,
            ng_config=model_config,
            superseded=self._reader.superseded_sectors(update_packages),
            years=window_years,
        )
        self._reader.read(update_packages, data)

        logger.info('Validating input data')
        validate_all(data, strict=common_config.strict_validation)
        return data

    def build_from_data(self, data: NGData) -> NGModel:
        """Build (but do not solve) the model from already-loaded data, with the retained configs.

        Parameters
        ----------
        data : NGData
            Loaded and validated data, e.g. from :meth:`load_data`.

        Returns
        -------
        NGModel
            The built, unsolved model (also retained as :attr:`model`).
        """
        if self._ng_config is None:
            raise RuntimeError('build_from_data called before load_data')
        self._model = NGModel(
            model_data=data, common_config=self.common_config, ng_config=self._ng_config
        )
        # a solver holds the model it last solved, so a new model needs a new one
        self._opt = None
        self._solver_name = None
        return self._model

    def update_model(self, update_packages: Sequence[UpdatePackage], **kwargs) -> NGModel:
        """Apply inbound update packages to the built model in place, without rebuilding it.

        Parameters
        ----------
        update_packages : Sequence[UpdatePackage]
            Applied in order by :class:`NGModelUpdateReader`.  Supplied demand is written exactly,
            through ``NGModel.set_external_demand``.

        Returns
        -------
        NGModel
            The same model instance, updated.

        Raises
        ------
        NotImplementedError
            If a package type has no built-model handler.
        """
        self._model_reader.read(update_packages, self.model)
        return self.model

    def _select_solver(self, solver_name: str | None) -> tuple[Any, str | None]:
        """Probe for a convex-QP-capable solver and set its options.

        Parameters
        ----------
        solver_name : str or None
            Force this ``SolverFactory`` name; ``None`` takes the first available candidate (see
            :meth:`solve_model`).

        Returns
        -------
        tuple
            The solver and the name it was chosen under.

        Raises
        ------
        RuntimeError
            If no candidate solver is available.
        """
        if solver_name is None:
            # Ordering:
            #   1-3. the Gurobi bindings, which lead purely for speed -- in-memory
            #        appsi_gurobi first (no LP-file I/O), then gurobi_direct, then the classic
            #        'gurobi' shell interface. All three handle a QP; gurobipy 12.0.1 is
            #        installed here, earlier envs had none of them.
            #   4.   'highs': the current pyomo.contrib.solver interface (also what
            #        select_solver() hands the electricity path), which builds a Hessian and
            #        solves a convex QP, so a Gurobi-free env still solves, less robustly than
            #        Gurobi on this model (see the docstring).
            #   5.   'ipopt': an interior-point NLP solver, not a project dependency, so it is
            #        reached only when neither of the above is installed.
            #
            # 'appsi_highs' is deliberately NOT a candidate: it calls
            # generate_standard_repn(quadratic=False) internally and so raises DegreeError on any
            # quadratic objective, still true in pyomo 6.10.1.
            #
            # Confirm which was chosen from the log line below, or from HiGHS's own output under
            # tee, which reports "1476 Hessian nonzeros" for the full model.
            candidates = ['appsi_gurobi', 'gurobi_direct', 'gurobi', 'highs', 'ipopt']
        else:
            candidates = [solver_name]

        opt = None
        chosen = None
        for cand in candidates:
            try:
                trial = SolverFactory(cand)
                if trial.available(exception_flag=False):
                    opt = trial
                    chosen = cand
                    logger.info('Selected %s solver', cand)
                    break
            except Exception as exc:  # noqa: BLE001 - probing, any failure means 'try the next'
                logger.debug('C-NGMM: solver %s unavailable (%s)', cand, exc)

        if opt is None:
            raise RuntimeError(f'C-NGMM: none of the candidate solvers are available: {candidates}')

        # Tighten solver options for the convex QP rewrite, Gurobi's barrier method
        # is the standard QP path; HiGHS auto-detects QP and uses an interior-point.
        # Apply the Gurobi QP options for the classic
        # 'gurobi' interface too (the available one here), not just appsi_gurobi.
        # Set QP options via the interface-appropriate API
        # (APPSI uses .gurobi_options; classic uses .options). Barrier is the QP path;
        # duals requested.

        elif chosen in {'gurobi', 'gurobi_direct', 'appsi_gurobi'}:
            opt.options['Method'] = 2  # barrier (default for QP, explicit for safety)
            opt.options['QCPDual'] = 1  # request meaningful duals on the QCP
            opt.options['BarConvTol'] = 1e-6

        return opt, chosen

    def solve_model(self, **kwargs) -> tuple[ModelType, IterationStatus]:
        """Solve the built model, a convex QP, and report how the solve terminated.

        Solves ``self.model``, so ``build_model()`` must have been called first.  The NGMM-aligned
        QP rewrite needs a convex-QP-capable solver, which rules out the ``select_solver()`` default
        in src/cnems/integrator/utilities.py that the electricity path uses; this method
        probes for one instead.

        Parameters
        ----------
        **kwargs
            ``solver_name`` : str, optional
                Force this specific Pyomo ``SolverFactory`` name instead of probing.  No fallback
                is attempted, so an unavailable name raises rather than quietly landing on
                something else -- which is the point when a run has to be reproducible, or when
                comparing solvers.  Any other keyword is ignored.

        Returns
        -------
        tuple[ModelType, IterationStatus]
            The model type (for accounting) and the status of the solve:  ``ERROR`` if the
            solver did not reach optimality; otherwise ``PENALTY`` if any demand went unserved
            (see :meth:`_in_penalty`), else ``USABLE``.  A non-optimal solve is reported by
            return value, not raised, so callers must check: the model is left holding whatever
            values the failed solve produced.  A ``PENALTY`` solve's results are accurate and
            still sent to coupled models -- the unserved-demand price is the signal they need to
            pull demand down -- but an iterative run will not stop on it.

        Raises
        ------
        RuntimeError
            If no candidate solver is available.

        Notes
        -----
        Left to itself, the method takes the first available of, in order::

            appsi_gurobi, gurobi_direct, gurobi, highs, ipopt

        The three Gurobi entries lead purely for speed (in-memory, no LP-file round trip);
        ``highs``, the current ``pyomo.contrib.solver`` interface, builds a Hessian and solves
        the convex QP, so a Gurobi-free environment still solves.  HiGHS is less robust than
        Gurobi on this model. Pass ``solver_name`` when a result has to
        be reproduced or compared across machines.  ``appsi_highs`` is
        not a candidate and ``solver_name='appsi_highs'`` will not work:  it calls
        ``generate_standard_repn(quadratic=False)`` internally and so raises ``DegreeError`` on
        this model's quadratic objective (still true in pyomo 6.10.1).

        ``ipopt`` comes last.  It is an interior-point solver for nonlinear programs and not a
        dependency of this project (the electricity model's nonlinear learning uses it too), so
        the probe reaches it only when neither Gurobi nor HiGHS is present; force it with
        ``solver_name='ipopt'``.  It solves the cases HiGHS fails, and on the test configuration
        its prices through ``NGModel.poll_gas_price`` match HiGHS's to within 1e-6 $/MMBtu, at
        about three times the solve time.

        Gurobi is additionally pinned to the barrier method with duals requested and
        ``BarConvTol`` at 1e-6; HiGHS detects the QP and picks an interior-point method itself.
        The solver actually chosen is logged at INFO.  It is chosen on the first solve of a built
        model and kept for later solves of the same model, so a model updated in place is
        re-solved by pushing only what changed; :meth:`build_model` drops it, and a different
        ``solver_name`` replaces it.
        """
        # TODO:  Clean up the comments on IterationStatus above
        solver_name = kwargs.pop('solver_name', None)
        logger.debug('Requested solver: %s', solver_name)
        # keep the solver for later solves of this model; asking for another one replaces it
        if self._opt is None or solver_name not in (None, self._solver_name):
            self._opt, self._solver_name = self._select_solver(solver_name)
        opt, chosen = self._opt, self._solver_name

        logger.info('C-NGMM: solving with %s (QP) …', chosen)
        # No tee= here, so the solver's own output is not shown, and `results` is used for the
        # termination check below and then discarded rather than returned.  load_solutions=False
        # keeps that check reachable:  'highs' raises from inside solve() when asked to load a
        # solution that an infeasible run never produced.  Variable values and duals land on the
        # model at load_from() instead.
        results = opt.solve(self.model, load_solutions=False)

        if not check_optimal_termination(results):
            logger.error('C-NGMM: non-optimal solve! Results:\n%s', results)
            self._last_status = IterationStatus.ERROR
            return ModelType.NATURAL_GAS, IterationStatus.ERROR

        self.model.solutions.load_from(results)
        logger.info('C-NGMM: solve complete, status %s', results.solver.termination_condition)

        # A shortfall still solves, so it has to be said.  The status is PENALTY rather than
        # ERROR:  the price in a short region, the penalty within solver tolerance, is the signal
        # a coupled model needs to pull its demand down, so the results are still sent, but an
        # iterative run must not stop here.  Only an optimal solve has solved values to inspect,
        # so this follows the ERROR check.
        status = IterationStatus.PENALTY if self._in_penalty(self.model) else IterationStatus.USABLE
        self._last_status = status
        return ModelType.NATURAL_GAS, status

    @staticmethod
    def _in_penalty(model: NGModel) -> bool:
        """Check a solved model for unserved demand, which marks the solve as ``PENALTY``.

        Each short region-year is listed in a warning, with the total.

        Parameters
        ----------
        model : NGModel
            A solved model; only its ``unserved`` values are read.

        Returns
        -------
        bool
            True if ``unserved`` exceeds ``UNSERVED_PENALTY_TOL`` in any region-year.
        """
        short: dict[tuple[str, int], float] = {}
        for (region, year), var in model.unserved.items():
            quantity = value(var, exception=False)
            if quantity is not None and quantity > UNSERVED_PENALTY_TOL:
                short[region, year] = quantity
        if short:
            logger.warning(
                'C-NGMM: %.4g Bcf of demand unserved in %d region-year(s), priced at the '
                'unserved-demand penalty; solve status PENALTY: %s',
                sum(short.values()),
                len(short),
                ', '.join(f'{r} {y} {q:.4g} Bcf' for (r, y), q in sorted(short.items())),
            )
        return bool(short)

    def full_postprocess(self, **kwargs):
        """Write the result CSVs for the solved model.

        Extracts production, pipeline flows, prices, storage and the regional balance, and
        writes them to ``<output_folder>/natural_gas/``. ``report`` derives the
        tables itself, so this does not depend on the extraction calls commented out in
        ``solve_model``.
        """
        scenario_dir = self.common_config.output_folder / 'natural_gas'
        report(m=self.model, output_dir=scenario_dir)

    def iteration_postprocess(self, **kwargs):
        """Not implemented; C-NGMM is not yet wired into the iterative integrator."""

    def get_objective_value(self) -> float | None:
        """Get the solved objective value (``total_cost``, in dollars)."""
        return value(self.model.total_cost)

    # ---- myopic hooks (see MyopicModelSequencer) ----

    @property
    def model_type(self) -> ModelType:
        """``ModelType.NATURAL_GAS``."""
        return ModelType.NATURAL_GAS

    @property
    def ledger_variables(self) -> dict[str, tuple[str, list[str]]]:
        """:data:`LEDGER_VARIABLES`, each with its results table."""
        return {name: (NG_TABLE_NAME[name], columns) for name, columns in LEDGER_VARIABLES.items()}

    @property
    def ledger_tables(self) -> list[str]:
        """The tables of :attr:`ledger_variables`, and the price table."""
        return [*super().ledger_tables, PRICE_TABLE]

    def load_window(
        self, common_config: CommonConfig, model_config: NGConfig, mi: MyopicIndex
    ) -> NGData:
        """Load the data for the window's analysis years (see :meth:`load_data`).

        Nothing from earlier windows adjusts it:  the model has no year-to-year link.

        Parameters
        ----------
        common_config : CommonConfig
            The ``[common]`` settings, with ``myopic`` settings.
        model_config : NGConfig
            The ``[natural_gas]`` settings.
        mi : MyopicIndex
            The window to load.

        Returns
        -------
        NGData
            The validated data for ``mi.included_analysis_years``.
        """
        return self.load_data(common_config, model_config, window_years=mi.included_analysis_years)

    def write_window(self, mi: MyopicIndex, status: IterationStatus) -> None:
        """Write the window's components (see the base class) and its regional gas prices.

        Parameters
        ----------
        mi : MyopicIndex
            The window just accepted.
        status : IterationStatus
            Its solve status.
        """
        prices = self.model.poll_gas_price()
        self.ledger.write(
            PRICE_TABLE,
            ['region', 'year', 'gas_price'],
            [(gi.region, gi.year, price) for gi, price in prices.items()],
        )
        super().write_window(mi, status)


if __name__ == '__main__':
    config_path = PROJECT_ROOT / 'run_configs/basic_ng_config.toml'
    common_config, remainder = parse_config_file(config_path)
    common_config.make_scenario_dir()
    setup_control_loop_logging(common_config.output_folder / 'run.log')
    logger.info('Trial run from sequencer')
    status = NGSequencer().run(common_config, NGConfig(**remainder.pop('natural_gas')))
    if status is IterationStatus.ERROR:
        sys.exit(1)
