"""
Created as part of the C-NEMS Project.

Written by:  J. F. Hyink
Contact:  jeff@westernspark.us
Created on:  6/16/26

A listing of the individual models and run modes

"""

from collections.abc import Sequence
from enum import Enum, unique


@unique
class ModelType(Enum):
    """The individual models available to a run."""

    ALL = 'all'  # indicator implying all models (except DEV_MODELS)
    ELECTRICITY = 'electricity'
    NATURAL_GAS = 'natural_gas'

    # Testing and Development Models
    MAGIC = 'magic'  # for testing/dev
    MAGIC_HSM = 'magic_hsm'  # test model for the coupling with natural gas

    # the test suite's magic network (tests/integrator/magic_network.py); not in the registry
    MAGIC_DEMAND = 'magic_demand'
    MAGIC_PRICE = 'magic_price'
    MAGIC_SUPPLY = 'magic_supply'


@unique
class RunMode(Enum):
    """Defines the different modes that the model can be run in."""

    STANDALONE = 'standalone'
    STANDALONE_MYOPIC = 'standalone myopic'  # one model, solved window by window
    INTEGRATED_JACOBI = 'integrated jacobi'
    INTEGRATED_GS = 'integrated gs'
    RPS_FEASIBILITY = 'rps_feasibility'  # electricity:  load the data and report, no solve


# the development models, which ``ModelType.ALL`` leaves out unless they are named
DEV_MODELS: frozenset[ModelType] = frozenset(
    {
        ModelType.MAGIC,
        ModelType.MAGIC_HSM,
        ModelType.MAGIC_DEMAND,
        ModelType.MAGIC_PRICE,
        ModelType.MAGIC_SUPPLY,
    }
)


def resolve_models_to_run(models: Sequence[ModelType]) -> list[ModelType]:
    """Expand a ``models_to_run`` list into the concrete models it names.

    ``ModelType.ALL`` expands to every production model, in enum order; the models in
    ``DEV_MODELS`` are included only when named.  A list without ``ALL`` is returned as given.

    Parameters
    ----------
    models : sequence of ModelType
        The configured ``models_to_run``.

    Returns
    -------
    list of ModelType
        The models to run; never contains ``ModelType.ALL``.
    """
    if ModelType.ALL not in models:
        return list(models)
    excluded = {ModelType.ALL} | (DEV_MODELS - set(models))
    return [model for model in ModelType if model not in excluded]
