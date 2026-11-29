"""SQLite table-recreation helpers for schema changes beyond `ALTER TABLE`.

Requires `apswutils`. Use `recreate_table` inside Python migration scripts when changing column constraints, types, or defaults that SQLite's `ALTER TABLE` or `Table.transform()` cannot express directly.
"""
# - order: 2
# - title: Table migration helpers

from pathlib import Path
from apswutils import Database  # type: ignore

__all__ = ["recreate_table"]


def recreate_table(
    db_path: Path,       # Path to the SQLite database file
    table_name: str,     # Name of the table to recreate
    new_column_defs: str,# Comma-separated SQLite column definitions (and optional table constraints)
) -> None:
    """Update a SQLite table by recreating it with `new_column_defs` and copying existing rows.

    Implements SQLite's 12-step table-recreation pattern inside a transaction with foreign-key checks toggled around the swap and verified via `PRAGMA foreign_key_check`. `new_column_defs` must include at least all existing columns in `table_name`.
    """
    db = Database(db_path)
    table = db[table_name]
    col_names = ",".join(c.name for c in table.columns)
    stmt = f"""BEGIN TRANSACTION;
PRAGMA foreign_keys=OFF;

CREATE TABLE {table.name}_new (
{new_column_defs}
);

INSERT INTO {table.name}_new ({col_names})
    SELECT {col_names}
    FROM {table.name};

DROP TABLE {table.name};

ALTER TABLE {table.name}_new RENAME TO {table.name};

PRAGMA foreign_key_check;
COMMIT;
PRAGMA foreign_keys=ON;"""
    db.execute(stmt)
