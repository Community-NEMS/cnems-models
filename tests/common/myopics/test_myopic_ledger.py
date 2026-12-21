"""
Created as part of the C-NEMS Project.

Written by:  J. F. Hyink
Written with:  Claude Opus 5.5 (Anthropic)
Contact:  jeff@westernspark.us
Created on:  12/18/26

Tests for MyopicLedger on a scratch results database:  scenario isolation, the year cut, and
the checks on what it is asked to write.

"""

from contextlib import closing
from pathlib import Path

import pytest

from cnems.common.database.connection import connect
from cnems.common.database.create_db import CORE_SCHEMA, create_db
from cnems.common.myopics.myopic_ledger import MyopicLedger

COLUMNS = ('region', 'tech', 'step', 'year', 'capacity_builds')


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    """A results database holding two registered scenarios, ``a`` and ``b``."""
    path = tmp_path / 'results.sqlite'
    create_db(path, [CORE_SCHEMA])
    with closing(connect(path)) as conn, conn:
        conn.executemany(
            'INSERT INTO scenario (name, common_config) VALUES (?, ?)', [('a', '{}'), ('b', '{}')]
        )
    return path


def test_ledger_rejects_unusable_tables_and_columns(db_path: Path) -> None:
    """A table without a year, or a column the table lacks, is refused.

    The objective of this test is to show that the ledger refuses, before touching any data, a
    table it could not cut by year (``objective_results``), a table it does not own, and a
    column the table does not have.
    """
    with pytest.raises(ValueError, match='scenario and year'):
        MyopicLedger(db_path, 'a', ['objective_results'])

    ledger = MyopicLedger(db_path, 'a', ['capacity_builds'])
    with pytest.raises(ValueError, match='not a ledger table'):
        ledger.write('capacity_total', COLUMNS, [])
    with pytest.raises(ValueError, match='no column'):
        ledger.write('capacity_builds', ('region', 'year', 'not_a_column'), [])
