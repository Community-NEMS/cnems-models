"""
Created as part of the C-NEMS Project.

Written by:  J. F. Hyink
Written with:  Claude Opus 5.5 (Anthropic)
Contact:  jeff@westernspark.us
Created on:  12/21/26

NOTE:  THIS MODULE IS SPAWNED ONCE PER WORKER (MULTIPROCESSING PROCESS) SO IT MUST BE READ
       AS AN INDEPENDENT, ISOLATED INSTANCE IN ONE PROCESS.  MORE BELOW:

A worker process that holds one model's sequencer for a whole run.

Each :class:`ModelWorker` is a single-worker process pool:  its initializer creates the model's
sequencer in the worker process, which keeps it between calls, and the control process sends it
work with :meth:`ModelWorker.submit`.  Only the call's arguments and its return value cross the
process boundary, so both must be picklable; the sequencer and its model never cross.

"""

import logging
from collections.abc import Callable, Sequence
from concurrent.futures import Future, ProcessPoolExecutor
from multiprocessing import get_context
from pathlib import Path
from time import perf_counter
from typing import Any, Self

from cnems.common.common_config import CommonConfig, ModelConfig
from cnems.common.log_setup import _scenario_log
from cnems.common.model_sequencer import IterationResult, ModelSequencer
from cnems.common.models_modes import ModelType
from cnems.common.update_package import ExchangeSpec, UpdatePackage
from cnems.integrator.iterative_sequencer import IterativeSequencer

logger = logging.getLogger(__name__)

# ---- worker side:  one copy of each per worker process ----

# These module-level globals are the right way for the Process Worker to hold "state"
# in a spawned process...
_SEQUENCER: ModelSequencer[Any, Any, Any] | None = None
"""The sequencer this worker process holds, created by :func:`_install`."""
_MODEL_TYPE: ModelType | None = None
_LOG_FILE: Path | None = None


def _install(
    model_type: ModelType,
    sequencer_class: type[ModelSequencer[Any, Any, Any]],
    exchange: ExchangeSpec,
    log_file: Path,
) -> None:
    """Create the worker's sequencer; the executor's initializer, run once per worker process.

    Parameters
    ----------
    model_type : ModelType
        The model the worker runs, named in its log.
    sequencer_class : type of ModelSequencer
        Created with ``exchange``.
    exchange : ExchangeSpec
        The run's exchanges and crosswalks, handed to the sequencer.
    log_file : Path
        The model's log; every call on this worker is logged there.
    """
    global _SEQUENCER, _MODEL_TYPE, _LOG_FILE
    _MODEL_TYPE, _LOG_FILE = model_type, log_file
    with _scenario_log(log_file):
        try:
            _SEQUENCER = sequencer_class(exchange)
        except Exception:
            logger.exception('%s worker failed to start; the run will stop', model_type.value)
            raise


def _call(fn: Callable[..., Any], *args: Any) -> Any:
    """Run ``fn(sequencer, *args)`` on the held sequencer, logging to the model's log.

    Raises
    ------
    RuntimeError
        If the process holds no sequencer (not a :class:`ModelWorker` process).
    Exception
        Whatever ``fn`` raises, after it is logged to the model's log.
    """
    if _SEQUENCER is None or _MODEL_TYPE is None or _LOG_FILE is None:
        raise RuntimeError('no sequencer in this process; call through a ModelWorker')
    with _scenario_log(_LOG_FILE):
        try:
            return fn(_SEQUENCER, *args)
        except Exception:
            # logged here so the failure lands in the model's own log; the future re-raises it in
            # the control process
            logger.exception('%s worker raised; the run will stop', _MODEL_TYPE.value)
            raise


def build_step(
    sequencer: ModelSequencer[Any, Any, Any],
    common_config: CommonConfig,
    model_config: ModelConfig,
) -> float:
    """Build the held sequencer's model, with no update packages.

    Built without packages, so every package arrives through ``update_model``.

    Parameters
    ----------
    sequencer : ModelSequencer
        The worker's sequencer.
    common_config : CommonConfig
        Common run configuration.
    model_config : ModelConfig
        The model's config.

    Returns
    -------
    float
        The build's wall time, seconds.
    """
    start = perf_counter()
    sequencer.build_model(common_config, model_config)
    return perf_counter() - start


def update_step(
    sequencer: ModelSequencer[Any, Any, Any], update_packages: Sequence[UpdatePackage]
) -> IterationResult:
    """One iteration for the held model:  apply the packages routed to it, then solve it.

    Parameters
    ----------
    sequencer : ModelSequencer
        The worker's sequencer, its model already built by :func:`build_step`.
    update_packages : Sequence[UpdatePackage]
        Every package currently routed to the model, passed to ``update_model``.

    Returns
    -------
    IterationResult
        The solve's result, with an ``update`` timing added.
    """
    start = perf_counter()
    sequencer.update_model(update_packages)
    update_seconds = perf_counter() - start
    result = IterativeSequencer.solve_iteration(sequencer)
    result.timings['update'] = update_seconds
    return result


def postprocess_step(sequencer: ModelSequencer[Any, Any, Any]) -> None:
    """Write the held model's final results with its ``full_postprocess``.

    Parameters
    ----------
    sequencer : ModelSequencer
        The worker's sequencer, holding its last solved model.
    """
    sequencer.full_postprocess()


# ---- control side ----


class ModelWorker:
    """One worker process that holds one model's sequencer for its whole life.

    Parameters
    ----------
    model_type : ModelType
        The model the worker runs.
    sequencer_class : type of ModelSequencer
        The model's sequencer.  Pickled by name, so it must be importable in the worker process.
    exchange : ExchangeSpec
        The run's exchanges and crosswalks.
    log_file : Path
        The model's log; its folder must exist.
    """

    def __init__(
        self,
        model_type: ModelType,
        sequencer_class: type[ModelSequencer[Any, Any, Any]],
        exchange: ExchangeSpec,
        log_file: Path,
    ) -> None:
        """Start the worker process, which creates the sequencer as it starts."""
        # dev note:  a single-worker pool is the simplest way to pin a model to one process.  If
        #            the loop later needs per-call timeouts, restarting a dead worker, or progress
        #            reported mid-solve, this class could instead run a multiprocessing.Process
        #            directly, with a command loop over a Pipe; submit() and close() keep the
        #            same interface, so the callers would not change.
        self.model_type = model_type
        # spawn, so every platform starts workers the same way; max_tasks_per_child stays None,
        # since a replaced worker would come back without its sequencer
        self._executor = ProcessPoolExecutor(
            max_workers=1,
            mp_context=get_context('spawn'),
            initializer=_install,
            initargs=(model_type, sequencer_class, exchange, log_file),
        )

    def submit(self, fn: Callable[..., Any], *args: Any) -> Future:
        """Queue ``fn(sequencer, *args)`` on the worker; returns at once.

        Parameters
        ----------
        fn : callable
            A module-level function (it is pickled by name) taking the sequencer first.
        *args
            Picklable arguments for ``fn``.

        Returns
        -------
        Future
            Holds ``fn``'s return value, or re-raises its exception.  A worker that failed to
            start, or died, raises ``BrokenProcessPool``.
        """
        return self._executor.submit(_call, fn, *args)

    def close(self) -> None:
        """Stop the worker, cancelling queued calls; a running call is waited for."""
        self._executor.shutdown(cancel_futures=True)

    def __enter__(self) -> Self:
        """Use the worker as a context manager, closed on exit."""
        return self

    def __exit__(self, *exc: object) -> None:
        """Close the worker."""
        self.close()
