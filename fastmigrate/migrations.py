"""Recreate SQLite tables when ALTER TABLE cannot express a migration."""
# - order: 2
# - title: Table migration helpers

import sqlite3
from pathlib import Path
from .core import _existing_db

__all__ = ["recreate_table"]


def recreate_table(
    db_path: Path,       # Path to the SQLite database file
    table_name: str,     # Name of the table to recreate
    new_column_defs: str,# Comma-separated SQLite column definitions (and optional table constraints)
) -> None:
    """Rebuild a table in one transaction. Include all existing columns in `new_column_defs`.

    Rows referencing the table survive the swap, even with `ON DELETE CASCADE`.
    Foreign-key violations roll the transaction back.
    """
    def quote(name): return '"' + name.replace('"', '""') + '"'
    old, new = quote(table_name), quote(table_name + '_new')
    with _existing_db(db_path) as db, db:
        db.execute('PRAGMA foreign_keys=OFF')
        db.execute('BEGIN')
        cols = ', '.join(quote(c) for c, in db.execute('SELECT name FROM pragma_table_info(?)', (table_name,)))
        db.execute(f'CREATE TABLE {new} ({new_column_defs})')
        db.execute(f'INSERT INTO {new} ({cols}) SELECT {cols} FROM {old}')
        db.execute(f'DROP TABLE {old}')
        db.execute(f'ALTER TABLE {new} RENAME TO {old}')
        if bad := db.execute('PRAGMA foreign_key_check').fetchone():
            raise sqlite3.IntegrityError(f'Foreign key violation: {bad}')
