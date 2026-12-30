"""
Created as part of the C-NEMS Project.

Written by:  J. F. Hyink
Written with:  Claude Opus 5.5 (Anthropic)
Contact:  jeff@westernspark.us
Created on:  12/18/26

Connection and run-level helpers for the results database.

"""

import logging
import sqlite3
from contextlib import closing
from pathlib import Path

from cnems.common.common_config import CommonConfig
from cnems.common.database.create_db import CORE_SCHEMA, create_db

logger = logging.getLogger(__name__)


def connect(db_path: Path) -> sqlite3.Connection:
    """Open the results database with foreign keys enforced.

    Parameters
    ----------
    db_path : Path
        The database file.

    Returns
    -------
    sqlite3.Connection
        An open connection; the caller closes it.
    """
    conn = sqlite3.connect(db_path)
    conn.execute('PRAGMA foreign_keys = ON')
    return conn


def register_scenario(db_path: Path, common_config: CommonConfig, status: str = 'running') -> None:
    """Create the schema if needed and insert or overwrite this run's ``scenario`` row.

    A row already held under the scenario name is updated in place (time, config, status); its
    results are left for the writers to clear.

    Parameters
    ----------
    db_path : Path
        The database file; created if missing.
    common_config : CommonConfig
        The run's config; ``scenario_name`` is the key, the whole config is stored as JSON.
    status : str, optional
        The run status to record.  ``'running'`` by default.
    """
    create_db(db_path, [CORE_SCHEMA])
    with closing(connect(db_path)) as conn, conn:
        conn.execute(
            'INSERT INTO scenario (name, common_config, run_status) VALUES (?, ?, ?) '
            'ON CONFLICT (name) DO UPDATE SET created_at = CURRENT_TIMESTAMP, '
            'common_config = excluded.common_config, run_status = excluded.run_status',
            (common_config.scenario_name, common_config.model_dump_json(), status),
        )
    logger.info('Registered scenario %r in %s', common_config.scenario_name, db_path)


def reset_scenario(db_path: Path, common_config: CommonConfig, status: str = 'running') -> None:
    """Delete everything held under this run's scenario name, then register it afresh.

    The ``scenario`` row is deleted with foreign keys on, so every results table's rows for the
    scenario go with it, every model's and ``objective_results`` included.  Other scenarios are
    untouched.

    Parameters
    ----------
    db_path : Path
        The database file; created if missing.
    common_config : CommonConfig
        The run's config; ``scenario_name`` is the key, the whole config is stored as JSON.
    status : str, optional
        The run status to record.  ``'running'`` by default.
    """
    create_db(db_path, [CORE_SCHEMA])
    with closing(connect(db_path)) as conn, conn:
        conn.execute('DELETE FROM scenario WHERE name = ?', (common_config.scenario_name,))
        conn.execute(
            'INSERT INTO scenario (name, common_config, run_status) VALUES (?, ?, ?)',
            (common_config.scenario_name, common_config.model_dump_json(), status),
        )
    logger.info('Reset scenario %r in %s', common_config.scenario_name, db_path)


def set_run_status(db_path: Path, scenario: str, status: str) -> None:
    """Set the ``run_status`` of a registered scenario.

    Parameters
    ----------
    db_path : Path
        The database file.
    scenario : str
        The scenario name.
    status : str
        The status to record.
    """
    with closing(connect(db_path)) as conn, conn:
        conn.execute('UPDATE scenario SET run_status = ? WHERE name = ?', (status, scenario))


def write_objective(
    db_path: Path, scenario: str, model: str, status: str, objective: float | None
) -> None:
    """Insert or replace a model's row in ``objective_results``.

    Parameters
    ----------
    db_path : Path
        The database file.
    scenario : str
        The (registered) scenario name.
    model : str
        The model's name, e.g. ``ModelType.ELECTRICITY.value``.
    status : str
        The model's solve status for the run.
    objective : float | None
        The run's objective value; None where no whole-run total applies.
    """
    with closing(connect(db_path)) as conn, conn:
        conn.execute(
            'INSERT OR REPLACE INTO objective_results (scenario, model, solve_status, objective) '
            'VALUES (?, ?, ?, ?)',
            (scenario, model, status, objective),
        )
