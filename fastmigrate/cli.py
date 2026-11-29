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
    parser = argparse.ArgumentParser(prog="fastmigrate_create_db", description=create_db.__doc__)
    parser.add_argument("--db", default=db, type=Path)
    parser.add_argument("--config_path", default=config_path, type=Path)
    args = parser.parse_args(argv)

    db_path, _ = _get_config(args.config_path, args.db)
    print(f"Creating database at {db_path}")
    try:
        file_existed_before = db_path.exists()
        ver = core.create_db(db_path)
        if not db_path.exists():
            print(f"Error: Expected database file to be created at {db_path}")
            sys.exit(1)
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
    parser = argparse.ArgumentParser(prog="fastmigrate_enroll_db", description=enroll_db.__doc__)
    parser.add_argument("--db", default=db, type=Path)
    parser.add_argument("--migrations", default=migrations, type=Path)
    parser.add_argument("--config_path", default=config_path, type=Path)
    args = parser.parse_args(argv)

    db_path, migrations_path = _get_config(args.config_path, args.db, args.migrations)
    try:
        db_version = core.get_db_version(db_path)
        print(f"Cannot enroll, since this database is already managed.\nIt is marked as version {db_version}")
        sys.exit(1)
    except sqlite3.Error: pass
    if not migrations_path.exists(): migrations_path.mkdir(parents=True)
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
    parser = argparse.ArgumentParser(prog="fastmigrate_run_migrations", description=run_migrations.__doc__)
    parser.add_argument("--db", default=db, type=Path)
    parser.add_argument("--migrations", default=migrations, type=Path)
    parser.add_argument("--config_path", default=config_path, type=Path)
    parser.add_argument("-v", "--verbose", action="store_true", default=verbose)
    args = parser.parse_args(argv)

    core.setup_logging(args.verbose)
    db_path, migrations_path = _get_config(args.config_path, args.db, args.migrations)
    success = core.run_migrations(db_path, migrations_path)
    if not success: sys.exit(1)


def check_version(
    db: Path = DEFAULT_DB,              # Path to the SQLite database file
    config_path: Path = DEFAULT_CONFIG, # Path to `.fastmigrate` INI config file
    argv: list[str] | None = None,      # Optional argument list (defaults to `sys.argv[1:]`)
) -> None:
    "Print the installed `fastmigrate` version and the database's current migration version (`fastmigrate_check_version`)."
    parser = argparse.ArgumentParser(prog="fastmigrate_check_version", description=check_version.__doc__)
    parser.add_argument("--db", default=db, type=Path)
    parser.add_argument("--config_path", default=config_path, type=Path)
    args = parser.parse_args(argv)

    print(f"FastMigrate version: {version('fastmigrate')}")
    db_path, _ = _get_config(args.config_path, args.db)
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
    parser = argparse.ArgumentParser(prog="fastmigrate_backup_db", description=backup_db.__doc__)
    parser.add_argument("--db", default=db, type=Path)
    parser.add_argument("--config_path", default=config_path, type=Path)
    args = parser.parse_args(argv)

    db_path, _ = _get_config(args.config_path, args.db)
    if core.create_db_backup(db_path) is None: sys.exit(1)


def _get_config(config_path: Path, db: Path, migrations: Path = DEFAULT_MIGRATIONS) -> tuple[Path, Path]:
    "Resolve `(db_path, migrations_path)` with precedence CLI args > `.fastmigrate` > defaults."
    if config_path.exists():
        cfg = configparser.ConfigParser()
        cfg.read(config_path)
        if "paths" in cfg:
            db_path = Path(cfg["paths"]["db"]) if "db" in cfg["paths"] and db == DEFAULT_DB else db
            migrations_path = Path(cfg["paths"]["migrations"]) if "migrations" in cfg["paths"] and migrations == DEFAULT_MIGRATIONS else migrations
            return db_path, migrations_path
    return db, migrations
