r"""
Created as part of the C-NEMS Project.

Written by:  J. F. Hyink
Written with:  Claude Opus 5.6 (Anthropic)
Contact:  jeff@westernspark.us
Created on:  12/29/26

The magic network:  small linear models that exchange scalars, for testing the iterators.

Each model's value is a constant plus a weighted sum of the values the others last sent it::

    demand = 100 - 0.5 price
    price  =  16 + 0.4 demand - 0.2 supply
    supply =  20 + 0.5 price

The packages exchanged when all three models run::

                    +-------------+
                    | MagicPrice  |
                    +-------------+
                     ^ /       \ ^
                    / /         \ \
                 1 / / 2       3 \ \ 4
                  / /             \ \
                 / v               v \
        +-------------+         +-------------+
        | MagicDemand |         | MagicSupply |
        +-------------+         +-------------+

    #   Package              Sender        Receiver      Carries
    --  -------------------  ------------  ------------  -------
    1   MagicDemandToPrice   MagicDemand   MagicPrice    demand
    2   MagicPriceToDemand   MagicPrice    MagicDemand   price
    3   MagicPriceToSupply   MagicPrice    MagicSupply   price
    4   MagicSupplyToPrice   MagicSupply   MagicPrice    supply

Demand and supply exchange nothing directly; they affect each other only through price.  Without
the supply model, packages 3 and 4 are left out of the run.

An input that has not arrived, or whose sender is not run, counts as zero.  When every model's
weights sum to less than 1 in magnitude, Jacobi and Gauss-Seidel iteration both converge from any
start and in any order, to the values :func:`expected_values` solves for.  To add a model, name it
in ``ModelType``, subclass :class:`MagicNodeSequencer`, and add a package type per receiver.

Kept in a module rather than in ``conftest.py`` because spawned Jacobi workers import these
classes by name.


"""

import json
import logging
import os
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from functools import singledispatchmethod
from typing import ClassVar, Literal

import numpy as np
from pydantic import ConfigDict, Field

from cnems.common.common_config import CommonConfig, ModelConfig
from cnems.common.integrated_model import IntegratedModel
from cnems.common.model_sequencer import IterationStatus, ModelSequencer
from cnems.common.models_modes import ModelType
from cnems.common.update_package import (
    ExchangeSpec,
    UpdatePackage,
    UpdatePackageReader,
    UpdatePackageWriter,
)
from cnems.common.update_package.update_package import register_package
from cnems.integrator.region_crosswalk import CrosswalkSet

logger = logging.getLogger(__name__)

SCRIPTED_FAILURE = 'scripted failure'
"""The message of the exception a ``'raise'`` event raises."""


# ---- packages:  one type per sender and receiver ----


@dataclass(frozen=True, kw_only=True)
class MagicValuePackage(UpdatePackage):
    """One model's value, sent to one other model."""

    value: float

    @property
    def size(self) -> int:
        """A single scalar."""
        return 1


@register_package
@dataclass(frozen=True, kw_only=True)
class MagicDemandToPrice(MagicValuePackage):
    """Demand, for the price model."""

    sender: ClassVar[ModelType] = ModelType.MAGIC_DEMAND
    receivers: tuple[ModelType, ...] = (ModelType.MAGIC_PRICE,)
    label: str = 'Demand'


@register_package
@dataclass(frozen=True, kw_only=True)
class MagicPriceToDemand(MagicValuePackage):
    """Price, for the demand model."""

    sender: ClassVar[ModelType] = ModelType.MAGIC_PRICE
    receivers: tuple[ModelType, ...] = (ModelType.MAGIC_DEMAND,)
    label: str = 'Price'


@register_package
@dataclass(frozen=True, kw_only=True)
class MagicPriceToSupply(MagicValuePackage):
    """Price, for the supply model."""

    sender: ClassVar[ModelType] = ModelType.MAGIC_PRICE
    receivers: tuple[ModelType, ...] = (ModelType.MAGIC_SUPPLY,)
    label: str = 'Price'


@register_package
@dataclass(frozen=True, kw_only=True)
class MagicSupplyToPrice(MagicValuePackage):
    """Supply, for the price model."""

    sender: ClassVar[ModelType] = ModelType.MAGIC_SUPPLY
    receivers: tuple[ModelType, ...] = (ModelType.MAGIC_PRICE,)
    label: str = 'Supply'


MAGIC_PACKAGES: tuple[type[MagicValuePackage], ...] = (
    MagicDemandToPrice,
    MagicPriceToDemand,
    MagicPriceToSupply,
    MagicSupplyToPrice,
)


# ---- the shared model, config, reader and writer ----


class MagicNodeConfig(ModelConfig):
    """Settings shared by every magic network model.

    Attributes
    ----------
    events : dict of int to {'ERROR', 'PENALTY', 'raise'}
        What the model's *n*-th solve does instead of returning ``BEST``:  return that status, or
        raise.  An ``ERROR`` solve leaves the model's value as it was.
    """

    model_config = ConfigDict(extra='forbid')

    events: dict[int, Literal['ERROR', 'PENALTY', 'raise']] = Field(default_factory=dict)


class MagicNode(IntegratedModel):
    """One model of the network:  ``value = constant + sum(weight * input)``.

    Parameters
    ----------
    label : str
        Display name.
    constant : float
    weights : Mapping of ModelType to float
        The weight of each sender's value.
    """

    def __init__(self, label: str, constant: float, weights: Mapping[ModelType, float]) -> None:
        super().__init__()
        self._label = label
        self.constant = constant
        self.weights = weights
        self.inputs: dict[ModelType, float] = {}
        self.value: float | None = None

    @property
    def label(self) -> str:
        """Display name."""
        return self._label

    @property
    def regions(self) -> frozenset[str]:
        """None:  the network exchanges scalars."""
        return frozenset()

    def solve(self) -> None:
        """Set :attr:`value` from the held inputs."""
        self.value = self.constant + sum(
            weight * self.inputs.get(sender, 0.0) for sender, weight in self.weights.items()
        )


class MagicNodeReader(UpdatePackageReader[MagicNode]):
    """Holds each received value on the model, by sender."""

    # pyrefly does not see singledispatchmethod as a descriptor, so flags the override
    @singledispatchmethod
    def apply_package(self, update_package: UpdatePackage, data: MagicNode) -> None:  # type: ignore[bad-override]
        """Reject a package type with no registered handler."""
        raise NotImplementedError(f'No handler for type: {type(update_package)}')

    # pyrefly cannot type either form of singledispatchmethod.register against typeshed
    @apply_package.register  # type: ignore[no-matching-overload]
    def _(self, update_package: MagicValuePackage, data: MagicNode) -> None:
        """Hold the value, rejecting one from a sender the model gives no weight."""
        if update_package.sender not in data.weights:
            raise ValueError(f'{data.label} takes no input from {update_package.sender}')
        data.inputs[update_package.sender] = update_package.value


class MagicNodeWriter(UpdatePackageWriter[MagicNode]):
    """Sends the model's value in each package type its model is the sender of."""

    def __init__(
        self,
        model_type: ModelType,
        outbound: Collection[type[UpdatePackage]],
        crosswalks: CrosswalkSet,
    ) -> None:
        """Name the sending model, then initialize the base (which reads :attr:`builders`)."""
        self._model_type = model_type
        super().__init__(outbound, crosswalks)

    @property
    def builders(self) -> Mapping[type[UpdatePackage], Callable[[MagicNode], UpdatePackage]]:
        """One builder per package type the model sends."""

        def builder(
            package_type: type[MagicValuePackage],
        ) -> Callable[[MagicNode], UpdatePackage]:
            return lambda model: package_type(value=model.value, source=self._model_type)

        return {t: builder(t) for t in MAGIC_PACKAGES if t.sender is self._model_type}


# ---- the shared sequencer, and one subclass per model ----


class MagicNodeSequencer(ModelSequencer[MagicNode, MagicNodeConfig, MagicNode]):
    """Sequencer for every magic network model; a subclass sets the class attributes.

    Attributes
    ----------
    model_type : ModelType
    constant : float
    weights : Mapping of ModelType to float
        The weight of each sender's value.
    """

    model_type: ClassVar[ModelType]
    constant: ClassVar[float]
    weights: ClassVar[Mapping[ModelType, float]]

    def __init__(self, exchange: ExchangeSpec | None = None) -> None:
        """Initialize the sequencer, writing its share of ``exchange``."""
        super().__init__(exchange)
        self._config = MagicNodeConfig()
        self._reader = MagicNodeReader()
        self._writer = MagicNodeWriter(
            self.model_type, self._exchange.outbound_for(self.model_type), self._exchange.crosswalks
        )
        self.builds = 0
        self.updates = 0
        self.solves = 0

    @property
    def reader(self) -> MagicNodeReader:
        """Holds received values on the model."""
        return self._reader

    @property
    def writer(self) -> MagicNodeWriter:
        """Sends the model's value."""
        return self._writer

    def build_model(
        self,
        common_config: CommonConfig,
        model_config: MagicNodeConfig,
        update_packages: Sequence[UpdatePackage] | None = None,
        **kwargs,
    ) -> MagicNode:
        """Build the model and apply any packages to it."""
        self._common_config = common_config
        self._config = model_config
        self._model = MagicNode(self.model_type.value, self.constant, self.weights)
        self._reader.read(update_packages, self._model)
        self.builds += 1
        return self._model

    def update_model(self, update_packages: Sequence[UpdatePackage], **kwargs) -> MagicNode:
        """Replace the held inputs with the packages' values."""
        self.model.inputs.clear()
        self._reader.read(update_packages, self.model)
        self.updates += 1
        return self.model

    def solve_model(self, **kwargs) -> tuple[ModelType, IterationStatus]:
        """Solve the model, or do what the config scripts for this solve."""
        self.solves += 1
        event = self._config.events.get(self.solves)
        if event == 'raise':
            raise RuntimeError(SCRIPTED_FAILURE)
        status = IterationStatus[event] if event else IterationStatus.BEST
        if status is not IterationStatus.ERROR:
            self.model.solve()
        self._last_status = status
        return self.model_type, status

    def get_objective_value(self) -> float | None:
        """Get the model's value, which the convergence test tracks."""
        return self.model.value

    def full_postprocess(self, **kwargs) -> None:
        """Write the value, the call counts, and this process's id to ``<model>.json``."""
        record = {
            'value': self.model.value,
            'builds': self.builds,
            'updates': self.updates,
            'pid': os.getpid(),
        }
        path = self.common_config.output_folder / f'{self.model_type.value}.json'
        path.write_text(json.dumps(record))

    def iteration_postprocess(self, **kwargs) -> None:
        """No-op."""


class MagicDemandSequencer(MagicNodeSequencer):
    """Demand falls with price."""

    model_type = ModelType.MAGIC_DEMAND
    constant = 100.0
    weights: ClassVar = {ModelType.MAGIC_PRICE: -0.5}


class MagicPriceSequencer(MagicNodeSequencer):
    """Price rises with demand and falls with supply."""

    model_type = ModelType.MAGIC_PRICE
    constant = 16.0
    weights: ClassVar = {ModelType.MAGIC_DEMAND: 0.4, ModelType.MAGIC_SUPPLY: -0.2}


class MagicSupplySequencer(MagicNodeSequencer):
    """Supply rises with price."""

    model_type = ModelType.MAGIC_SUPPLY
    constant = 20.0
    weights: ClassVar = {ModelType.MAGIC_PRICE: 0.5}


MAGIC_NETWORK: dict[ModelType, type[MagicNodeSequencer]] = {
    cls.model_type: cls for cls in (MagicDemandSequencer, MagicPriceSequencer, MagicSupplySequencer)
}


def expected_values(models: Sequence[ModelType]) -> dict[ModelType, float]:
    """Solve the network's equations directly:  the values an iterative run must reach.

    Parameters
    ----------
    models : sequence of ModelType
        The models run; the others' values count as zero.

    Returns
    -------
    dict of ModelType to float

    Raises
    ------
    ValueError
        If a model's weights do not sum to less than 1 in magnitude, so convergence is not
        guaranteed.
    """
    weights = np.array([[MAGIC_NETWORK[r].weights.get(s, 0.0) for s in models] for r in models])
    if (np.abs(weights).sum(axis=1) >= 1).any():
        raise ValueError(f'Convergence is not guaranteed for weights\n{weights}')
    constants = np.array([MAGIC_NETWORK[m].constant for m in models])
    solution = np.linalg.solve(np.eye(len(models)) - weights, constants)
    return dict(zip(models, solution.tolist(), strict=True))
