"""
Created as part of the C-NEMS Project.

Written by:  J. F. Hyink
Contact:  jeff@westernspark.us
Created on:  7/16/26

A rough framework for sequencers (runners) that build & solve models to common-ize control signals

"""

import logging
from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass, field
from enum import Enum
from time import perf_counter

from cnems.common.common_config import CommonConfig, ModelConfig
from cnems.common.integrated_model import IntegratedModel
from cnems.common.models_modes import ModelType
from cnems.common.update_package import (
    ExchangeSpec,
    UpdatePackage,
    UpdatePackageReader,
    UpdatePackageWriter,
)

logger = logging.getLogger(__name__)


class IterationStatus(Enum):
    """A non-pyomo basis for making continuation decisions.

    Attributes
    ----------
    BEST
        Solved to optimality.
    USABLE
        Solved; the results are sound to use and to stop on.
    PENALTY
        Solved, and the objective and results are accurate, but the model leaned on a soft limit
        (e.g. unmet demand priced at a penalty).  Its updates are sent, but an iterative run must
        not stop on it.
    ERROR
        No usable solution.
    """

    BEST = 1
    USABLE = 2
    PENALTY = 3
    ERROR = 4


# statuses whose solve leaves results a model's writer can read, and whose outbound packages are
# routed onward; any other status sends no updates
ALLOW_OUTBOUND_UPDATES: frozenset[IterationStatus] = frozenset(
    {IterationStatus.BEST, IterationStatus.USABLE, IterationStatus.PENALTY}
)

# statuses an iterative run may stop on; a model in any other status (e.g. PENALTY) keeps the run
# going until the iteration limit
ALLOW_TERMINATION: frozenset[IterationStatus] = frozenset(
    {IterationStatus.BEST, IterationStatus.USABLE}
)


@dataclass
class IterationResult:
    """One model's worth of finished work for a single iteration, returned from a worker process.

    Must stay picklable -- workers are spawned, so every field crosses a process boundary.

    Attributes
    ----------
    model_type : ModelType
        The model that produced this result.
    status : IterationStatus
        The solve status reported by the model's sequencer.
    objective_value : float | None
        The solved objective value, or ``None`` for models that have no objective.
    update_packages : list of UpdatePackage
        The packages this model wants routed onward to its receivers.
    label : str
        The model's display name (``IntegratedModel.label``); falls back to the model type.
    timings : dict of str to float
        Wall-clock seconds for this model's steps in the iteration, e.g. ``build``, ``update``,
        ``solve`` and ``collect``.  Empty when nothing was timed.
    """

    model_type: ModelType
    status: IterationStatus
    objective_value: float | None
    update_packages: list[UpdatePackage]
    label: str = ''
    timings: dict[str, float] = field(default_factory=dict)

    def __post_init__(self) -> None:
        """Default the label to the model type's value when the sequencer supplied none."""
        if not self.label:
            self.label = self.model_type.value

    def pprint(self, indent: int = 0) -> str:
        """Render a 4-line summary: model, status, objective value, and update package types.

        Returns
        -------
        str
            The packages are named by class only -- their payloads are not summarized.
        """
        obj_value = 'n/a' if self.objective_value is None else f'{self.objective_value:,.2f}'
        package_names = [type(package).__name__ for package in self.update_packages]
        ind = ' ' * indent if indent else ''
        return ind.join(
            (
                '',
                f'IterationResult for model: {self.model_type.value}\n',
                f'  status:               {self.status.name}\n',
                f'  objective value:      {obj_value}\n',
                f'  update packages sent: {package_names}',
            )
        )


class ModelSequencer[ModelT: IntegratedModel, ConfigT: ModelConfig, DataT](ABC):
    """A sequencer for a model that may be subject to integrated runs.

    Generic in the model, config, and loaded-data types so an implementation can name the
    concrete types it handles (e.g. ``ModelSequencer[PowerModel, ElecConfig,
    ParamData]``) without narrowing an inherited parameter type, which would be a Liskov
    violation.

    Type Parameters
    ---------------
    ModelT
        The concrete :class:`~cnems.common.integrated_model.IntegratedModel` this
        sequencer builds.
    ConfigT
        The model-specific pydantic config that :meth:`build_model` consumes.
    DataT
        The loaded-data object that :attr:`reader` applies inbound update packages to.
    """

    def __init__(self, exchange: ExchangeSpec | None = None) -> None:
        """Initialize the state every sequencer holds:  no model, config, or solve yet.

        Parameters
        ----------
        exchange : ExchangeSpec, optional
            The run's exchanges, from which an implementation builds its :attr:`writer`.
            Omitted (a standalone run), it is empty and the writer writes nothing.
        """
        self._exchange: ExchangeSpec = exchange if exchange is not None else ExchangeSpec.empty()
        self._model: ModelT | None = None
        self._common_config: CommonConfig | None = None
        self._last_status: IterationStatus | None = None

    @property
    def model(self) -> ModelT:
        """The model instance this sequencer owns.

        Raises
        ------
        RuntimeError
            If accessed before :meth:`build_model`.
        """
        if self._model is None:
            raise RuntimeError('Model has not been built yet; call build_model() first.')
        return self._model

    @property
    def common_config(self) -> CommonConfig:
        """The common config the model was built from.

        Raises
        ------
        RuntimeError
            If accessed before :meth:`build_model`.
        """
        if self._common_config is None:
            raise RuntimeError('Config is not available; call build_model() first.')
        return self._common_config

    @property
    def last_status(self) -> IterationStatus | None:
        """Status of the most recent solve, or ``None`` before one."""
        return self._last_status

    @abstractmethod
    def build_model(
        self,
        common_config: CommonConfig,
        model_config: ConfigT,
        update_packages: Sequence[UpdatePackage] | None = None,
        **kwargs,
    ) -> ModelT:
        """Build a model new model instance."""
        ...

    @abstractmethod
    def update_model(self, update_packages: Sequence[UpdatePackage], **kwargs) -> ModelT:
        """Bring the built model up to date with the inbound update packages.

        ``update_packages`` is the full current set routed to the model (each sender's latest
        accepted packages), not the change since the last call.  The result must be the model a
        build with those packages would give:  update in place, writing values rather than
        increments so a repeated package changes nothing, or rebuild from the kept configs.
        """
        ...

    @abstractmethod
    def solve_model(self, **kwargs) -> tuple[ModelType, IterationStatus]:
        """Solve the model."""
        ...

    @abstractmethod
    def full_postprocess(self, **kwargs):
        """Perform "full" postprocessing of the model results."""
        ...

    @abstractmethod
    def iteration_postprocess(self, **kwargs):
        """Perform postprocessing of the model results for each iteration."""
        ...

    @property
    @abstractmethod
    def reader(self) -> UpdatePackageReader[DataT]:
        """Applies inbound update packages to this model's loaded data."""
        ...

    @property
    @abstractmethod
    def writer(self) -> UpdatePackageWriter[ModelT]:
        """Builds this model's outbound update packages from the solved model."""
        ...

    def get_outbound_updates(self) -> list[UpdatePackage]:
        """Get the outbound update packages written by :attr:`writer`.

        Returns
        -------
        list[UpdatePackage]
            The writer's packages, or nothing if :attr:`last_status` is not among
            ``ALLOW_OUTBOUND_UPDATES`` -- an unusable solve leaves no results to read.
        """
        if self.last_status not in ALLOW_OUTBOUND_UPDATES:
            logger.warning(
                '%s: no usable solve (status %s); sending no updates',
                type(self).__name__,
                self.last_status,
            )
            return []
        return self.writer.write(self.model)

    @abstractmethod
    def get_objective_value(self) -> float | None:
        """Get the solved objective value, or ``None`` for a model with no objective."""
        return None

    def run(self, common_config: CommonConfig, model_config: ConfigT, **kwargs) -> IterationStatus:
        """Run the model stand-alone:  build, solve, and (unless the solve failed) postprocess.

        The scenario output folder is claimed here unless ``common_config`` already holds one,
        so a caller running several models can claim it once for all of them.  Logging is left
        to the caller.

        Parameters
        ----------
        common_config : CommonConfig
            Common run configuration.
        model_config : ConfigT
            The model-specific config this sequencer builds from.
        **kwargs
            Forwarded to :meth:`build_model` and :meth:`solve_model`.

        Returns
        -------
        IterationStatus
            The solve status; ``ERROR`` means no results were written.
        """
        if not common_config.has_output_folder:
            common_config.make_scenario_dir()
        label = type(self).__name__
        start = perf_counter()
        self.build_model(common_config, model_config, **kwargs)
        logger.info('%s: built in %0.2f s', label, perf_counter() - start)
        _, status = self.solve_model(**kwargs)
        if status is IterationStatus.ERROR:
            logger.error('%s: solve failed, no results written', label)
            return status
        logger.info('%s: solved with status %s', label, status.name)
        if (obj_value := self.get_objective_value()) is not None:
            logger.info('%s: objective value %0.2f', label, obj_value)
        self.full_postprocess()
        logger.info('%s: finished in %0.2f s', label, perf_counter() - start)
        return status
