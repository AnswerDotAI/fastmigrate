"Structured, versioned database migrations for SQLite and custom Python backends."

__version__ = "0.5.4"

from fastmigrate.core import (arun_migrations, create_database_backup, create_db, create_db_backup,
    ensure_versioned_db, get_db_version, run_migrations, setup_logging)

# Optional: recreate_table depends on apswutils, which is not required for the core runner.
try: from fastmigrate.migrations import recreate_table
except Exception:  # pragma: no cover
    def recreate_table(*args, **kwargs):  # type: ignore
        raise ImportError("fastmigrate.recreate_table requires the optional 'apswutils' dependency")

__all__ = [
    "run_migrations", "arun_migrations", "create_db", "get_db_version",
    "create_db_backup", "setup_logging", "recreate_table",
    "ensure_versioned_db", "create_database_backup",
]
