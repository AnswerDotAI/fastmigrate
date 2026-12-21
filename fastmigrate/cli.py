"""Command-line entry points for `fastmigrate` using stdlib `argparse` only.

Provides five console scripts (`fastmigrate_create_db`, `fastmigrate_enroll_db`, `fastmigrate_run_migrations`, `fastmigrate_check_version`, and `fastmigrate_backup_db`) with no non-stdlib CLI dependencies.

```bash
fastmigrate_create_db --db data/app.db
fastmigrate_run_migrations --db data/app.db --migrations migrations/
fastmigrate_check_version --db data/app.db
```

Path resolution precedence is CLI arguments, then `[paths]` in `.fastmigrate` (`db` and `migrations`), then defaults (`data/database.db` and `migrations`). Because default detection compares against those default values, passing a CLI argument equal to the default defers to `.fastmigrate` when present. Commands exit with status `1` on failure.
"""
# - order: 3
# - title: CLI commands

import argparse, configparser, sqlite3, sys
from importlib.metadata import version
from pathlib import Path

from fastmigrate import core

__all__ = ["create_db", "enroll_db", "run_migrations", "check_version", "backup_db"]

DEFAULT_DB = Path("data/database.db")
DEFAULT_MIGRATIONS = Path("migrations")
DEFAULT_CONFIG = Path(".fastmigrate")


def create_db(
    db: Path = DEFAULT_DB,              # Path to SQLite database file (created if missing)
    config_path: Path = DEFAULT_CONFIG, # Path to `.fastmigrate` INI config file
    argv: list[str] | None = None,      # Optional argument list (defaults to `sys.argv[1:]`)
) -> None:
    "Create a new versioned SQLite database at version `0` without modifying existing databases (`fastmigrate_create_db`)."
    db_path = _options(create_db, **locals()).db
    print(f"Creating database at {db_path}")
    try:
        file_existed_before = db_path.exists()
        ver = core.create_db(db_path)
        if not file_existed_before: print(f"Created new versioned SQLite database with version=0 at: {db_path}")
        else: print(f"A versioned database (version: {ver}) already exists at: {db_path}")
        sys.exit(0)
    except sqlite3.Error as e:
        print(f"An unversioned db already exists at {db_path}, or there was some other write error.\nError: {e}")
        sys.exit(1)
    except Exception as e:
        print(f"Unexpected error: {e}")
        sys.exit(1)


def enroll_db(
    db: Path = DEFAULT_DB,                      # Path to an existing unversioned SQLite database
    migrations: Path = DEFAULT_MIGRATIONS,      # Directory where `0001-initialize.sql` is written
    config_path: Path = DEFAULT_CONFIG,         # Path to `.fastmigrate` INI config file
    argv: list[str] | None = None,              # Optional argument list (defaults to `sys.argv[1:]`)
) -> None:
    "Enroll an existing SQLite database at version `1` and write its current schema to `0001-initialize.sql` (`fastmigrate_enroll_db`)."
    args = _options(enroll_db, **locals())
    db_path, migrations_path = args.db, args.migrations
    try:
        db_version = core.get_db_version(db_path)
        print(f"Cannot enroll, since this database is already managed.\nIt is marked as version {db_version}")
        sys.exit(1)
    except sqlite3.Error: pass
    migrations_path.mkdir(parents=True, exist_ok=True)
    initial_migration = migrations_path / "0001-initialize.sql"
    schema = core.get_db_schema(db_path)
    initial_migration.write_text(schema)
    core._ensure_meta_table(db_path)
    core._set_db_version(db_path, 1)


def run_migrations(
    db: Path = DEFAULT_DB,                  # Path to the SQLite database file
    migrations: Path = DEFAULT_MIGRATIONS,  # Path to the migrations directory
    config_path: Path = DEFAULT_CONFIG,     # Path to `.fastmigrate` INI config file
    verbose: bool = False,                  # Enable debug logging (`-v` / `--verbose`)
    argv: list[str] | None = None,          # Optional argument list (defaults to `sys.argv[1:]`)
) -> None:
    "Run all pending migrations against the configured database (`fastmigrate_run_migrations`)."
    args = _options(run_migrations, **locals())
    core.setup_logging(args.verbose)
    if not core.run_migrations(args.db, args.migrations): sys.exit(1)


def check_version(
    db: Path = DEFAULT_DB,              # Path to the SQLite database file
    config_path: Path = DEFAULT_CONFIG, # Path to `.fastmigrate` INI config file
    argv: list[str] | None = None,      # Optional argument list (defaults to `sys.argv[1:]`)
) -> None:
    "Print the installed `fastmigrate` version and the database's current migration version (`fastmigrate_check_version`)."
    db_path = _options(check_version, **locals()).db
    print(f"FastMigrate version: {version('fastmigrate')}")
    if not db_path.exists():
        print(f"Database file does not exist: {db_path}")
        sys.exit(1)
    try:
        db_version = core.get_db_version(db_path)
        print(f"Database version: {db_version}")
    except sqlite3.Error: print("Database is unversioned (no _meta table)")


def backup_db(
    db: Path = DEFAULT_DB,              # Path to the SQLite database file
    config_path: Path = DEFAULT_CONFIG, # Path to `.fastmigrate` INI config file
    argv: list[str] | None = None,      # Optional argument list (defaults to `sys.argv[1:]`)
) -> None:
    "Create a timestamped SQLite backup beside the database file (`fastmigrate_backup_db`)."
    db_path = _options(backup_db, **locals()).db
    if core.create_db_backup(db_path) is None: sys.exit(1)


def _options(cmd, argv, **defaults) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog=f"fastmigrate_{cmd.__name__}", description=cmd.__doc__)
    for key, value in defaults.items():
        if key == 'verbose': parser.add_argument("-v", "--verbose", action="store_true", default=value)
        else: parser.add_argument(f"--{key}", type=Path, default=value)
    args = parser.parse_args(argv)
    cfg = configparser.ConfigParser()
    cfg.read(args.config_path)
    if args.db == DEFAULT_DB: args.db = Path(cfg.get("paths", "db", fallback=args.db))
    if "migrations" in defaults and args.migrations == DEFAULT_MIGRATIONS:
        args.migrations = Path(cfg.get("paths", "migrations", fallback=args.migrations))
    return args
