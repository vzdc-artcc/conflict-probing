"""On-disk SQLite store for FAA data.

Tables keep every column of the source CSVs, but only requested rows are read into memory.
"""
import csv
import io
import os
import sqlite3
from contextlib import closing
from threading import Lock

from config import NAVDATA_DB_FILE

# Columns stored as numbers. Everything else stays text so IDs like "00R" are never altered.
# API responses expose these types, so declare a column here before exposing it as a number.
FLOAT_COLUMNS = {"LAT_DECIMAL", "LONG_DECIMAL", "SITE_NO"}
INTEGER_COLUMNS = {"POINT_SEQ", "Seq", "MIN_ALT", "MAX_ALT", "SPEED"}

INDEXES = {
    "APT_BASE": ["ARPT_ID"],
    "ARB_SEG": ["LOCATION_ID"],
    "ATC_BASE": ["FACILITY_ID", "ICAO_ID"],
    "AWY_BASE": ["AWY_ID"],
    "DP_RTE": ["TRANSITION_COMPUTER_CODE"],
    "FIX_BASE": ["FIX_ID"],
    "NAV_BASE": ["NAV_ID"],
    "STAR_CROSSING": ["STAR"],
    "STAR_RTE": ["TRANSITION_COMPUTER_CODE"],
    "PRD": ["Orig", "Dest"],
}

# One shared reader, so SQLite's page cache isn't duplicated for every API worker thread.
_reader: sqlite3.Connection | None = None
_reader_lock = Lock()


def query(sql, params=()):
    """Run a read-only query and return all rows as sqlite3.Row."""
    global _reader
    with _reader_lock:
        if _reader is None:
            _reader = _connect()
            _reader.row_factory = sqlite3.Row
        return _reader.execute(sql, params).fetchall()


def close_reader():
    global _reader
    with _reader_lock:
        if _reader is not None:
            _reader.close()
            _reader = None


def replace_tables(sources):
    """Replace tables from CSVs in one transaction.

    sources maps a table name to a function returning a fresh binary stream of its CSV.
    Readers see the old data until everything has loaded; on any error the old data is kept.
    """
    os.makedirs(os.path.dirname(NAVDATA_DB_FILE) or ".", exist_ok=True)
    with closing(_connect()) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("BEGIN IMMEDIATE")
        try:
            for table, open_csv in sources.items():
                try:
                    count = _load_table(db, table, open_csv, "utf-8-sig")
                except UnicodeDecodeError:
                    count = _load_table(db, table, open_csv, "latin-1")
                print(f"Loaded {count} rows into {table}")
            db.execute("COMMIT")
        except BaseException:
            db.execute("ROLLBACK")
            raise
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")


def _connect():
    # isolation_level=None: transactions are managed explicitly in replace_tables
    return sqlite3.connect(NAVDATA_DB_FILE, timeout=30, isolation_level=None, check_same_thread=False)


def _load_table(db, table, open_csv, encoding):
    with open_csv() as raw, io.TextIOWrapper(raw, encoding=encoding, newline="") as text:
        reader = csv.reader(text)
        columns = next(reader, None)
        if not columns:
            raise RuntimeError(f"CSV for {table} is empty")

        converters = [_converter(column) for column in columns]
        definitions = ", ".join(f'"{column}" {_sql_type(column)}' for column in columns)
        db.execute(f'DROP TABLE IF EXISTS "{table}"')
        db.execute(f'CREATE TABLE "{table}" ({definitions})')

        rows = (
            # short rows are padded with nulls; a row that is too long fails the refresh
            [convert(value) for convert, value in
             zip(converters, row + [""] * (len(columns) - len(row)), strict=True)]
            for row in reader if row
        )
        placeholders = ", ".join("?" * len(columns))
        count = db.executemany(f'INSERT INTO "{table}" VALUES ({placeholders})', rows).rowcount

    if count <= 0:
        raise RuntimeError(f"CSV for {table} has no rows")
    for column in INDEXES.get(table, []):
        collation = " COLLATE NOCASE" if table == "PRD" else ""  # PRD lookups ignore case
        db.execute(f'CREATE INDEX "{table}_{column}" ON "{table}" ("{column}"{collation})')
    return count


def _converter(column):
    number = float if column in FLOAT_COLUMNS else int if column in INTEGER_COLUMNS else None

    def convert(value):
        if value == "":
            return None
        if number is None:
            return value
        try:
            return number(value)
        except ValueError:
            return value  # one malformed value shouldn't fail the whole refresh

    return convert


def _sql_type(column):
    if column in FLOAT_COLUMNS:
        return "REAL"
    if column in INTEGER_COLUMNS:
        return "INTEGER"
    return "TEXT"
