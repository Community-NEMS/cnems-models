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


def test_sum_before_groups_cuts_and_skips_nulls(db_path: Path) -> None:
    """``sum_before`` sums one scenario's rows before a year, by the grouping columns.

    The objective of this test is to show that the sum is grouped as asked, takes only years
    before the cut, leaves out another scenario's rows and NULL values, and comes back empty when
    nothing precedes the cut.
    """
    rows = [
        ('R1', 'Solar', 1, 2030, 10.0),
        ('R2', 'Solar', 1, 2030, 5.0),
        ('R1', 'Solar', 2, 2031, 2.0),
        ('R1', 'Gas', 1, 2031, None),
        ('R1', 'Solar', 1, 2032, 100.0),  # at the cut, so left out
    ]
    ledger = MyopicLedger(db_path, 'a', ['capacity_builds'])
    ledger.write('capacity_builds', COLUMNS, rows)
    MyopicLedger(db_path, 'b', ['capacity_builds']).write(
        'capacity_builds', COLUMNS, [('R1', 'Solar', 1, 2030, 1000.0)]
    )

    by_tech = ledger.sum_before('capacity_builds', 'capacity_builds', ('tech',), 2032)
    assert by_tech == {('Solar',): pytest.approx(17.0)}
    by_location = ledger.sum_before(
        'capacity_builds', 'capacity_builds', ('region', 'tech', 'step'), 2031
    )
    assert by_location == {('R1', 'Solar', 1): 10.0, ('R2', 'Solar', 1): 5.0}
    assert ledger.sum_before('capacity_builds', 'capacity_builds', ('tech',), 2030) == {}


def test_sum_before_rejects_bad_columns(db_path: Path) -> None:
    """``sum_before`` refuses an unknown column and an empty grouping."""
    ledger = MyopicLedger(db_path, 'a', ['capacity_builds'])
    with pytest.raises(ValueError, match='no column'):
        ledger.sum_before('capacity_builds', 'not_a_column', ('tech',), 2030)
    with pytest.raises(ValueError, match='at least one column'):
        ledger.sum_before('capacity_builds', 'capacity_builds', (), 2030)
