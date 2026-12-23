"""
Created as part of the C-NEMS Project.

Written by:  J. F. Hyink
Contact:  jeff@westernspark.us
Created on:  12/18/26

creation script for the basic database

"""

import sqlite3
from contextlib import closing
from pathlib import Path

# schema for the run-level ``scenario`` table and the core model output tables
CORE_SCHEMA = Path(__file__).parent / 'core_schema.sql'


def create_db(path: Path, schemas: list[Path]) -> None:
    """Create (or extend) a SQLite database by running each schema script against it.

    Parameters
    ----------
    path : Path
        Database file; created, with its parent folders, if missing.
    schemas : list[Path]
        SQL script files, executed in order.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as conn:
        for schema in schemas:
            conn.executescript(Path(schema).read_text())
        conn.commit()
