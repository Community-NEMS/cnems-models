"""
Created as part of the C-NEMS Project.

Written by:  J. F. Hyink
Written with:  Claude Opus 5.5 (Anthropic)
Contact:  jeff@westernspark.us
Created on:  12/3/26

The ledger a model keeps during myopic iteration:  the decisions that carry from one window to
the next, held in the results database rather than in memory.

"""

from collections.abc import Iterable, Sequence
from contextlib import closing
from pathlib import Path

from cnems.common.database.connection import connect


def _quote(names: Iterable[str]) -> str:
    """Join ``names`` as double-quoted SQL identifiers."""
    return ', '.join(f'"{name}"' for name in names)


class MyopicLedger:
    """One scenario's year-indexed rows in a set of results-database tables.

    The ledger owns ``tables``:  every row it writes, reads, or drops carries its scenario, and
    each table must have ``scenario`` and ``year`` columns, so a window's rows can be dropped by
    year when it is re-solved.  What is written is up to the caller (any of a table's columns), so
    more tables can be carried without changing the ledger.
    """

    def __init__(self, db_path: Path, scenario: str, tables: Iterable[str]) -> None:
        """Bind the ledger to a scenario's rows in ``tables``.

        Parameters
        ----------
        db_path : Path
            The results database, already holding the tables (see ``create_db``).
        scenario : str
            The registered scenario whose rows the ledger owns.
        tables : Iterable[str]
            The tables the ledger owns.

        Raises
        ------
        ValueError
            If a table is missing or lacks a ``scenario`` or ``year`` column.
        """
        self.db_path = db_path
        self.scenario = scenario
        self._columns: dict[str, set[str]] = {}
        with closing(connect(db_path)) as conn:
            for table in tables:
                columns = {row[1] for row in conn.execute(f'PRAGMA table_info("{table}")')}
                if not columns:
                    raise ValueError(f'ledger table {table!r} is not in {db_path}')
                if not {'scenario', 'year'} <= columns:
                    raise ValueError(f'ledger table {table!r} needs scenario and year columns')
                self._columns[table] = columns

    @property
    def tables(self) -> list[str]:
        """The tables the ledger owns."""
        return list(self._columns)

    def _check(self, table: str, columns: Iterable[str] = ()) -> None:
        """Raise ValueError unless ``table`` is owned and holds every one of ``columns``."""
        if table not in self._columns:
            raise ValueError(f'{table!r} is not a ledger table; ledger tables are {self.tables}')
        if unknown := set(columns) - self._columns[table]:
            raise ValueError(f'table {table!r} has no column(s) {sorted(unknown)}')

    def write(self, table: str, columns: Sequence[str], rows: Iterable[tuple]) -> None:
        """Insert rows into ``table`` for this scenario, replacing any with the same key.

        Parameters
        ----------
        table : str
            A ledger table.
        columns : Sequence[str]
            The table columns each row fills, in order (``scenario`` is added).
        rows : Iterable[tuple]
            One tuple of values per row, matching ``columns``.

        Raises
        ------
        ValueError
            If ``table`` is not a ledger table or lacks one of ``columns``.
        """
        self._check(table, columns)
        names = _quote(('scenario', *columns))
        marks = ', '.join('?' * (len(columns) + 1))
        with closing(connect(self.db_path)) as conn, conn:
            conn.executemany(
                f'INSERT OR REPLACE INTO "{table}" ({names}) VALUES ({marks})',
                ((self.scenario, *row) for row in rows),
            )

    def read(
        self, table: str, columns: Sequence[str], before_year: int | None = None
    ) -> list[tuple]:
        """Read this scenario's rows of ``table``.

        Parameters
        ----------
        table : str
            A ledger table.
        columns : Sequence[str]
            The columns to return, in order.
        before_year : int, optional
            Only rows with ``year`` before this.  All rows by default.

        Returns
        -------
        list[tuple]
            One tuple per row, ordered as ``columns``.

        Raises
        ------
        ValueError
            If ``table`` is not a ledger table or lacks one of ``columns``.
        """
        self._check(table, columns)
        sql = f'SELECT {_quote(columns)} FROM "{table}" WHERE scenario = ?'
        params: tuple = (self.scenario,)
        if before_year is not None:
            sql += ' AND year < ?'
            params += (before_year,)
        with closing(connect(self.db_path)) as conn:
            return conn.execute(sql, params).fetchall()

    def sum_before(
        self, table: str, value: str, by: Sequence[str], before_year: int
    ) -> dict[tuple, float]:
        """Sum this scenario's ``value`` over the years before ``before_year``, grouped by ``by``.

        Rows with a NULL ``value`` are skipped.

        Parameters
        ----------
        table : str
            A ledger table.
        value : str
            The column to sum.
        by : Sequence[str]
            The columns to group by; at least one.
        before_year : int
            Only rows with ``year`` before this are summed.

        Returns
        -------
        dict[tuple, float]
            The sum by the tuple of ``by`` values; empty if no rows match.

        Raises
        ------
        ValueError
            If ``by`` is empty, or ``table`` is not a ledger table or lacks one of the columns.
        """
        if not by:
            raise ValueError('sum_before needs at least one column to group by')
        self._check(table, (value, *by))
        groups = _quote(by)
        sql = (
            f'SELECT {groups}, SUM("{value}") FROM "{table}" '
            f'WHERE scenario = ? AND year < ? AND "{value}" IS NOT NULL GROUP BY {groups}'
        )
        with closing(connect(self.db_path)) as conn:
            rows = conn.execute(sql, (self.scenario, before_year)).fetchall()
        return {tuple(row[:-1]): row[-1] for row in rows}

    def drop_years(self, from_year: int) -> list[int]:
        """Delete this scenario's rows for ``from_year`` and later from every ledger table.

        Parameters
        ----------
        from_year : int
            The first year to drop.

        Returns
        -------
        list[int]
            The years that held rows and were dropped, sorted; empty if none.
        """
        dropped: set[int] = set()
        with closing(connect(self.db_path)) as conn, conn:
            for table in self._columns:
                where = f'FROM "{table}" WHERE scenario = ? AND year >= ?'
                params = (self.scenario, from_year)
                dropped.update(
                    row[0] for row in conn.execute(f'SELECT DISTINCT year {where}', params)
                )
                conn.execute(f'DELETE {where}', params)
        return sorted(dropped)

    def clear_all(self) -> None:
        """Delete this scenario's rows from every ledger table."""
        with closing(connect(self.db_path)) as conn, conn:
            for table in self._columns:
                conn.execute(f'DELETE FROM "{table}" WHERE scenario = ?', (self.scenario,))
