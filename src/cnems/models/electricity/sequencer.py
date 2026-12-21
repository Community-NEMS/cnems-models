"""
Created as part of the C-NEMS Project.

Sequencer for the electricity model.

``ElectricitySequencer`` implements the ``ModelSequencer`` interface (build / update /
solve / postprocess) so the electricity model can be driven either standalone (``run``) or inside
an integrated run.
"""

from collections import defaultdict
from collections.abc import Collection, Mapping, Sequence
from logging import getLogger

import pyomo.environ as pyo
from pyomo.opt import check_optimal_termination
from pyomo.util.infeasible import log_infeasible_constraints

from cnems.common.common_config import CommonConfig
from cnems.common.database.connection import write_objective
from cnems.common.database.table_names import TABLE_NAME
from cnems.common.model_sequencer import IterationStatus
from cnems.common.models_modes import ModelType
from cnems.common.myopics.myopic_index import MyopicIndex
from cnems.common.myopics.myopic_sequencer import MyopicModelSequencer
from cnems.common.update_package import ExchangeSpec, UpdatePackage
from cnems.integrator.utilities import select_solver
from cnems.models.electricity.constants import UNMET_LOAD_PENALTY_TOL
from cnems.models.electricity.data_validation import validate_all
from cnems.models.electricity.elec_config import ElecConfig, ExpansionLearningType
from cnems.models.electricity.electricity_model import PowerModel
from cnems.models.electricity.learning import (
    calculate_cap_growth,
    calculate_tolerance,
    init_old_cap,
    update_expansion_cost,
)
from cnems.models.electricity.model_sets import ModelSets
from cnems.models.electricity.param_data import ParamData
from cnems.models.electricity.postprocessor import (
    core_variable_indices,
    export_variables_to_csv,
    get_known_column_names,
    transfer_tech_data,
)
from cnems.models.electricity.update_reader import (
    ElecModelUpdateReader,
    ElecUpdateReader,
)
from cnems.models.electricity.update_writer import ElecUpdateWriter

logger = getLogger(__name__)

# convergence controls for the linear-learning outer iteration.  The tolerance is on the largest
# change in cumulative builds for any (tech, year) between iterations, in MW.
_LEARNING_TOLERANCE = 100.0
_LEARNING_MAX_ITER = 20

# the variables each accepted myopic window writes through the ledger:  every core output variable.
# Only capacity_builds and capacity_retirements carry into later windows (carried_capacity, and
# prior_learning_builds for the builds' learning experience).
LEDGER_VARIABLES: tuple[str, ...] = tuple(core_variable_indices)


class ElectricitySequencer(MyopicModelSequencer[PowerModel, ElecConfig, ParamData]):
    """Build/solve orchestration for the electricity :class:`PowerModel`.

    Ports the functionality formerly held by ``runner.py`` into the
    :class:`~cnems.common.model_sequencer.ModelSequencer`
    interface, specialized to the ``(PowerModel, ElecConfig)`` pair. The built model plus the
    configs it was built from are retained on the instance so the solve/postprocess steps can run
    without re-threading arguments.
    """

    def __init__(self, exchange: ExchangeSpec | None = None):
        """Initialize the sequencer.

        Parameters
        ----------
        exchange : ExchangeSpec, optional
            The run's exchanges; this model's writer builds its share of them.  Omitted (a
            standalone run), the writer writes nothing.
        """
        super().__init__(exchange)
        self._elec_config: ElecConfig | None = None
        self._opt = None
        # whether the current model was built with update packages; see update_model
        self._built_with_packages = False
        self._reader = ElecUpdateReader()
        self._model_reader = ElecModelUpdateReader()
        self._writer = ElecUpdateWriter(
            self._exchange.outbound_for(ModelType.ELECTRICITY), self._exchange.crosswalks
        )

    @property
    def model(self) -> PowerModel:
        """The built electricity model.

        Raises
        ------
        RuntimeError
            If accessed before :meth:`build_model` (or construction with an explicit model).
        """
        if self._model is None:
            raise RuntimeError('Model has not been built yet; call build_model() first.')
        return self._model

    @model.setter
    def model(self, value: PowerModel):
        """Set the model instance.  Caution:  Alignment with config settings not checked."""
        self._model = value
        self._opt = None

    @property
    def reader(self) -> ElecUpdateReader:
        """Applies inbound packages to ``ParamData``."""
        return self._reader

    @property
    def writer(self) -> ElecUpdateWriter:
        """Writes the gas-burn package for the natural gas model."""
        return self._writer

    @property
    def elec_config(self) -> ElecConfig:
        """The electricity config the model was built from.

        Raises
        ------
        RuntimeError
            If accessed before :meth:`build_model`.
        """
        if self._elec_config is None:
            raise RuntimeError('Config is not available; call build_model() first.')
        return self._elec_config

    def load_data(
        self,
        common_config: CommonConfig,
        model_config: ElecConfig,
        update_packages: Sequence[UpdatePackage] | None = None,
        strict: bool | None = None,
        window_years: Collection[int] | None = None,
        carried_myopic_capacity: Mapping[tuple[str, str, int], float] | None = None,
        prior_learning_builds: Mapping[str, float] | None = None,
    ) -> tuple[ModelSets, ParamData]:
        """Preprocess the inputs, apply the update packages, and validate the result.

        Everything :meth:`build_model` does before the pyomo model is built; retains the configs.

        Parameters
        ----------
        common_config : CommonConfig
            Common run configuration.
        model_config : ElecConfig
            Electricity configuration.
        update_packages : Sequence[UpdatePackage], optional
            Update Packages applied to the read-in data by :class:`ElecUpdateReader`.
        strict : bool, optional
            Overrides ``common_config.strict_validation`` when given.
        window_years : Collection[int], optional
            A myopic window:  load only these summary years (see :class:`ModelSets`).
        carried_myopic_capacity : Mapping[tuple[str, str, int], float], optional
            Net MW from earlier myopic windows, added to ``available_capacity`` (see
            :class:`ParamData`).
        prior_learning_builds : Mapping[str, float], optional
            MW built by each technology in earlier myopic windows; the learning curves are
            rebased on it (see :meth:`ParamData.rebase_learning`).

        Returns
        -------
        tuple[ModelSets, ParamData]
            The validated sets and parameter data.
        """
        logger.info('Preprocessing')
        # invalidate the old stuff
        self._model = None
        self._opt = None

        self._elec_config = model_config
        self._common_config = common_config
        model_sets = ModelSets(common_config, model_config, window_years=window_years)
        logger.debug('Model set inputs produced')
        model_params = ParamData(
            common_config,
            model_config,
            model_sets,
            carried_myopic_capacity=carried_myopic_capacity,
            prior_learning_builds=prior_learning_builds,
        )
        logger.debug(
            'Model parameter inputs produced with %d dataframes and %d dictionaries',
            len(model_params.param_frames),
            len(model_params.param_dicts),
        )
        self._reader.read(update_packages, model_params)
        self._built_with_packages = bool(update_packages)

        logger.info('Validating input data')
        validate_all(
            model_sets,
            model_params,
            strict=common_config.strict_validation if strict is None else strict,
        )
        return model_sets, model_params

    def build_model(
        self,
        common_config: CommonConfig,
        model_config: ElecConfig,
        update_packages: Sequence[UpdatePackage] | None = None,
        **kwargs,
    ) -> PowerModel:
        """Load the data (:meth:`load_data`) and build (but do not solve) the electricity model.

        Ports ``runner.build_elec_model`` plus the preprocessing (``ModelSets`` / ``ParamData``)
        that ``runner.run_elec_model`` performed inline.

        Parameters
        ----------
        common_config : CommonConfig
            Common run configuration.
        model_config : ElecConfig
            Electricity configuration
        update_packages : Sequence[UpdatePackage], optional
            Update Packages applied to the read-in data by :class:`ElecUpdateReader`.

        Returns
        -------
        PowerModel
            The built, unsolved model (also retained as :attr:`model`).

        """
        _, model_params = self.load_data(common_config, model_config, update_packages)
        return self.build_from_data(model_params)

    def build_from_data(self, data: ParamData) -> PowerModel:
        """Build (but do not solve) the electricity model from already-loaded data.

        Parameters
        ----------
        data : ParamData
            Loaded and validated parameter data, e.g. from :meth:`load_data`; its
            ``model_sets`` and configs are the ones built from.

        Returns
        -------
        PowerModel
            The built, unsolved model (also retained as :attr:`model`).
        """
        logger.info('Building model')
        instance = PowerModel(
            data.model_sets,
            data,
            elec_config=data.elec_config,
            common_config=data.common_config,
        )
        # add electricity price dual
        instance.dual = pyo.Suffix(direction=pyo.Suffix.IMPORT)

        logger.info('Number of variables = %d', pyo.value(instance.nvariables()))
        logger.info('Number of constraints = %d', pyo.value(instance.nconstraints()))

        self._model = instance
        # a solver holds the model it last solved, so a new model needs a new one
        self._opt = None
        return instance

    def update_model(self, update_packages: Sequence[UpdatePackage], **kwargs) -> PowerModel:
        """Apply inbound update packages to the built model in place, without rebuilding it.

        The model must have been built without update packages.  Price adjustments are measured
        from the built ``generation_cost``, so one already scaled by a package at build time
        would be scaled again.

        Parameters
        ----------
        update_packages : Sequence[UpdatePackage]
            Applied in order by :class:`ElecModelUpdateReader`.

        Returns
        -------
        PowerModel
            The same model instance, updated.

        Raises
        ------
        ValueError
            If the model was built with update packages.
        NotImplementedError
            If a package type has no built-model handler.
        """
        if self._built_with_packages:
            raise ValueError(
                'update_model needs a model built without update packages; this one was built '
                'with some, so its supply prices already carry them.'
            )
        self._model_reader.read(update_packages, self.model)
        return self.model

    def solve_model(self, **kwargs) -> tuple[ModelType, IterationStatus]:
        """Solve the electricity model, iterating externally for linear learning.

        Ports ``runner.solve_elec_model``. For ``ExpansionLearningType.LINEAR`` this runs an
        outer solve loop until capacity converges (or the iteration cap is hit), re-pricing
        expansion costs with ``update_expansion_cost`` before each solve.

        The solver is created on the first solve of a built model and kept for later solves of
        the same model, so a model updated in place is re-solved by pushing only what changed.
        :meth:`build_model` drops it.

        Returns
        -------
        tuple[ModelType, IterationStatus]
            The model type and the solve status:  ``ERROR`` on non-optimal termination;
            otherwise ``PENALTY`` if any load went unmet (see :meth:`_in_penalty`), ``USABLE`` if
            linear learning stops at the iteration cap without converging, else ``BEST``.
        """
        instance = self.model
        if instance is None:
            raise RuntimeError('Solve called on model that has not been built.')
        if self._opt is None:
            self._opt = select_solver(
                instance,
                nonlinear=self.elec_config.expansion_learning_type
                is ExpansionLearningType.NONLINEAR,
            )

        logger.info('Solving model')

        status = IterationStatus.BEST
        if self.elec_config.expansion_learning_type == ExpansionLearningType.LINEAR:
            # run iterative (external) learning
            eps = float('inf')
            i = 0

            # initialize capacity to set pricing
            cap_growth = init_old_cap(instance)

            results = None

            while eps > _LEARNING_TOLERANCE and i < _LEARNING_MAX_ITER:
                # update learning costs in model.  Costs are set before each solve, so a converged
                # solve was priced from builds within tolerance of its own.
                update_expansion_cost(instance, new_cap=cap_growth)

                # solve model.  Solutions are loaded explicitly after the termination
                # check:  the 'highs' interface raises NoFeasibleSolutionError from inside
                # solve() if asked to load a solution that does not exist, and the values are
                # needed by calculate_cap_growth() below.
                results = self._opt.solve(instance, load_solutions=False)
                if not check_optimal_termination(results):
                    break  # leave the failed results for the common check below
                instance.solutions.load_from(results)

                # set new capacities and measure convergence
                new_cap_growth = calculate_cap_growth(instance)
                eps = calculate_tolerance(cap_growth=cap_growth, new_cap_growth=new_cap_growth)

                # update the cap growth for potential next iteration
                cap_growth = new_cap_growth

                logger.info('Tolerance in linear learning iteration %d: %0.4f', i, eps)
                i += 1

            if results is None:  # pragma: no cover - the loop always runs at least once
                raise RuntimeError('Linear learning loop exited without solving the model.')
            if i >= _LEARNING_MAX_ITER and eps > _LEARNING_TOLERANCE:
                logger.warning(
                    'Linear learning stopped at the %d iteration cap without converging; the '
                    'last change was %0.4f MW against a tolerance of %0.4f MW',
                    _LEARNING_MAX_ITER,
                    eps,
                    _LEARNING_TOLERANCE,
                )
                status = IterationStatus.USABLE
        else:
            results = self._opt.solve(instance, load_solutions=False)
            if check_optimal_termination(results):
                instance.solutions.load_from(results)

        # Check results
        if not check_optimal_termination(results):
            logger.error('Solve Failed.  Inspect solver log for more info.')
            logger.info(
                'Termination condition: '
                + str(results.solver.termination_condition)
                + ', status: '
                + str(results.solver.status)
            )
            self._last_status = IterationStatus.ERROR
            return ModelType.ELECTRICITY, IterationStatus.ERROR

        logger.info('Solve Successful')
        # only an optimal solve has solved values to inspect, so this follows the ERROR check;
        # unmet load outranks a capped learning loop, since an iterative run must not stop on it
        if self._in_penalty(instance):
            status = IterationStatus.PENALTY
        self._last_status = status
        return ModelType.ELECTRICITY, status

    @staticmethod
    def _in_penalty(model: PowerModel) -> bool:
        """Check a solved model for unmet load, which marks the solve as ``PENALTY``.

        The objective is accurate, but the model leaned on the unmet-load penalty rather than
        serving all load, so an iterative run should not stop on it.

        Parameters
        ----------
        model : PowerModel
            A solved model; only its ``unmet_load`` values are read.

        Returns
        -------
        bool
            True if ``unmet_load`` exceeds ``UNMET_LOAD_PENALTY_TOL`` in any index.
        """
        unmet: dict[tuple, float] = {}
        for index, var in model.unmet_load.items():
            quantity = pyo.value(var, exception=False)
            if quantity is not None and quantity > UNMET_LOAD_PENALTY_TOL:
                unmet[index] = quantity
        if unmet:
            logger.warning(
                'Unmet load of %.4g across %d (region, year, hour) index(es); solve status PENALTY',
                sum(unmet.values()),
                len(unmet),
            )
        return bool(unmet)

    def get_objective_value(self) -> float | None:
        """Get the solved total cost -- the electricity model's objective."""
        return pyo.value(self.model.total_cost)

    def iteration_postprocess(self, **kwargs):
        """No-op; the electricity model has nothing to do between iterations."""

    def full_postprocess(self, **kwargs) -> None:
        """Log solution diagnostics and export the model variables to CSV.

        Ports the reporting / export tail of ``runner.run_elec_model``.
        """
        instance = self.model

        logger.info('Displaying solution...')
        logger.info(f'instance.total_cost(): {pyo.value(instance.total_cost)}')

        logger.info('Logging infeasible constraints...')
        log_infeasible_constraints(instance, logger=logger)

        logger.info('dispatch cost value = %.2f', pyo.value(instance.dispatch_cost))
        logger.info('unmet load cost value = %.2f', pyo.value(instance.unmet_load_cost))
        logger.info('fixed om cost value = %.2f', pyo.value(instance.fixed_om_cost))
        if self.elec_config.capacity_expansion:
            logger.info('cap expansion value = %.2f', pyo.value(instance.capacity_expansion_cost))
        if self.elec_config.spinning_reserve_required:
            logger.info('op res value = %.2f', pyo.value(instance.operating_reserves_cost))
        if self.elec_config.ramping_required:
            logger.info('ramp cost value = %.2f', pyo.value(instance.ramp_cost))
        if self.elec_config.regional_exchange:
            logger.info('trade cost value = %.2f', pyo.value(instance.trade_cost))
        logger.info('Obj complete')

        scenario_dir = self.common_config.output_folder / 'electricity'
        export_variables_to_csv(instance, output_dir=scenario_dir / 'variables', core_only=True)
        logger.info('Transferring tech data (ids, labels, colors) to %s', scenario_dir)
        transfer_tech_data(self.common_config.common_data_path, scenario_dir)

    # ---- myopic hooks (see MyopicModelSequencer) ----

    @property
    def ledger_tables(self) -> list[str]:
        """The results tables of :data:`LEDGER_VARIABLES`."""
        return [TABLE_NAME[name] for name in LEDGER_VARIABLES]

    def load_window(
        self, common_config: CommonConfig, model_config: ElecConfig, mi: MyopicIndex
    ) -> ParamData:
        """Load the parameter data for the window's analysis years (see :meth:`load_data`).

        Parameters
        ----------
        common_config : CommonConfig
            Common run configuration.
        model_config : ElecConfig
            Electricity configuration.
        mi : MyopicIndex
            The window to load.

        Returns
        -------
        ParamData
            The validated data for ``mi.included_analysis_years``, its ``available_capacity``
            raised by the net capacity the ledger holds from before ``mi.base_year``, and its
            learning curves rebased on the builds from before it.
        """
        _, params = self.load_data(
            common_config,
            model_config,
            window_years=mi.included_analysis_years,
            carried_myopic_capacity=self.carried_capacity(mi),
            prior_learning_builds=self.prior_learning_builds(mi),
        )
        return params

    def carried_capacity(self, mi: MyopicIndex) -> dict[tuple[str, str, int], float]:
        """Net capacity (builds less retirements) the ledger holds from before ``mi.base_year``.

        Parameters
        ----------
        mi : MyopicIndex
            The window about to be loaded.

        Returns
        -------
        dict[tuple[str, str, int], float]
            MW by ``(region, tech, step)``; empty before any window is recorded.
        """
        net: defaultdict[tuple[str, str, int], float] = defaultdict(float)
        for name, sign in (('capacity_builds', 1.0), ('capacity_retirements', -1.0)):
            sums = self.ledger.sum_before(
                TABLE_NAME[name], name, ('region', 'tech', 'step'), before_year=mi.base_year
            )
            for (region, tech, step), mw in sums.items():
                if mw:
                    net[region, tech, step] += sign * mw
        if net:
            logger.info(
                'Carrying %0.1f MW net capacity across %d locations into window %s',
                sum(net.values()),
                len(net),
                mi,
            )
        return dict(net)

    def prior_learning_builds(self, mi: MyopicIndex) -> dict[str, float]:
        """Gross capacity built by each technology before ``mi.base_year``, from the ledger.

        The learning experience earlier windows leave to this one:  builds across every region
        and step, retirements not netted, as the learning curve counts them.

        Parameters
        ----------
        mi : MyopicIndex
            The window about to be loaded.

        Returns
        -------
        dict[str, float]
            MW by technology; empty before any window is recorded.
        """
        name = 'capacity_builds'
        sums = self.ledger.sum_before(TABLE_NAME[name], name, ('tech',), before_year=mi.base_year)
        return {tech: mw for (tech,), mw in sums.items() if mw}

    def write_window(self, mi: MyopicIndex, status: IterationStatus) -> None:
        """Write the accepted window's :data:`LEDGER_VARIABLES` to the ledger and log its outcome.

        Every index of each variable is written, one row per index in the window's analysis
        years.  A variable the model lacks under its switches (e.g. ``capacity_builds`` without
        capacity expansion, the trade variables without regional exchange) is skipped.

        Parameters
        ----------
        mi : MyopicIndex
            The window just accepted.
        status : IterationStatus
            Its solve status.
        """
        instance = self.model
        for name in LEDGER_VARIABLES:
            var = instance.component(name)
            # some variables are not present, depending on gates/switches...
            if var is None:
                continue
            columns = [*get_known_column_names(name), name]
            rows = (
                (*(idx if isinstance(idx, tuple) else (idx,)), pyo.value(v, exception=False))
                for idx, v in var.items()
            )
            self.ledger.write(TABLE_NAME[name], columns, rows)
        logger.info(
            'Myopic window %s accepted:  status %s, objective %0.2f',
            mi,
            status.name,
            self.get_objective_value(),
        )

    def postprocess_myopic_run(self) -> None:
        """Write the run's ``objective_results`` row:  its worst window status, no objective.

        A myopic run has no whole-run objective (the window objectives overlap when ``view``
        exceeds ``step``), so ``objective`` is NULL; each window's objective is logged as it is
        accepted.
        """
        status = self.myopic_run_status()
        write_objective(
            self.common_config.database_path,
            self.common_config.scenario_name,
            ModelType.ELECTRICITY.value,
            status.name if status else 'NONE',
            None,
        )
        logger.info('Myopic run complete:  status %s', status.name if status else None)
