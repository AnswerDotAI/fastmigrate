r"""Core migration runner, SQLite versioning helpers, and custom backend adapter loader.

`fastmigrate` is SQLite-first by default: call `create_db` to initialize a versioned database at version `0`, then `run_migrations` (or `arun_migrations` in async apps) to apply numbered `.sql`, `.py`, and `.sh` scripts in order.

If a `config.py` file exists at the root of `migrations_dir`, `run_migrations` and `arun_migrations` use it as a backend adapter (`get_connection`, `ensure_meta_table`, `get_version`, `set_version`, `execute_sql`, optional `close_connection`) against any database without assuming SQLite or filesystem paths. Any adapter hook may be sync or async.

Database helpers raise `FileNotFoundError` when a SQLite file is missing and `sqlite3.Error` when a database is unversioned or unreadable; `get_migration_scripts` raises `ValueError` on duplicate version numbers; custom backend loading raises `ImportError`, `AttributeError`, or `TypeError` for invalid `config.py` adapters.
"""
# - order: 1
# - title: Core migration API

import asyncio, hashlib, importlib.util, inspect, logging, re, sqlite3, subprocess, sys, warnings
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime
from pathlib import Path
from sys import stderr
from types import ModuleType
from typing import Any, Coroutine, Iterator, Dict, Optional

__all__ = [
    "run_migrations", "arun_migrations", "setup_logging",
    "create_db", "get_db_version", "create_db_backup", "get_db_schema",
    "get_migration_scripts", "extract_version_from_filename",
    "ensure_versioned_db", "create_database_backup",
]

_logger = logging.getLogger("fastmigrate")
_logger.addHandler(logging.NullHandler())


"""## Running migrations

Apply pending migrations synchronously with `run_migrations` or asynchronously with `arun_migrations`.
"""


def run_migrations(
    db_path: Any,          # SQLite file path, or any database identifier understood by a custom `config.py` adapter
    migrations_dir: Path,  # Directory containing numbered migration scripts (and optional `config.py` backend adapter)
    verbose: bool = False, # Enable debug logging (equivalent to calling `setup_logging(True)`)
) -> bool: # `True` when all pending migrations succeed, `False` on missing/unmanaged DB or script failure
    """Run all pending migrations in ascending version order.

    In default SQLite mode, `db_path` must already exist and be versioned (via `create_db` or `fastmigrate_enroll_db`). When `migrations_dir/config.py` is present, its adapter hooks handle connections, version tracking, and SQL execution (sync or async).
    """
    if verbose: setup_logging(True)
    directory = Path(migrations_dir)
    backend = _load_user_backend(directory)
    if backend is None: return _run_sqlite(Path(db_path), directory)
    return _run_async_blocking(_run_backend(db_path, directory, backend))


def _run_sqlite(db_path: Path, migrations_dir: Path) -> bool:
    _logger.debug(f"mode=sqlite db={db_path} migrations_dir={migrations_dir}")
    try: current = get_db_version(db_path)
    except FileNotFoundError as e:
        print(f"Error: {e}", file=stderr)
        print("The database file must exist before running migrations.", file=stderr)
        return False
    except sqlite3.Error:
        print(f"""Error: Cannot migrate the db at {db_path}.

This is because it is not managed by fastmigrate. Please do one of the following:

1. Create a new, managed db using `fastmigrate.create_db()` or
`fastmigrate_create_db`

2. Enroll your existing database, as described in
https://answerdotai.github.io/fastmigrate/enrolling.html""", file=stderr)
        return False

    scripts = get_migration_scripts(migrations_dir)
    for applied, (version, path) in enumerate(_pending(scripts, current)):
        if path.suffix == ".sql":
            try:
                with _existing_db(db_path) as conn: conn.executescript(path.read_text())
            except sqlite3.Error as e:
                print(f"Error executing SQL script {path}:\n  {e}", file=stderr)
                return _failed(path, applied)
        elif not _external(db_path, path): return _failed(path, applied)
        _set_db_version(db_path, version)
    return True


async def arun_migrations(
    db_path: Any,          # SQLite file path, or any database identifier understood by a custom `config.py` adapter
    migrations_dir: Path,  # Directory containing numbered migration scripts (and optional `config.py` backend adapter)
    verbose: bool = False, # Enable debug logging (equivalent to calling `setup_logging(True)`)
) -> bool: # `True` when all pending migrations succeed, `False` otherwise
    """Awaitable form of `run_migrations` for async applications.

    Custom backend hooks execute on the calling event loop. SQLite migrations run in a worker thread.
    """
    if verbose: setup_logging(True)
    directory = Path(migrations_dir)
    backend = _load_user_backend(directory)
    if backend is None: return await asyncio.to_thread(_run_sqlite, Path(db_path), directory)
    return await _run_backend(db_path, directory, backend)


def setup_logging(
    verbose: bool = False, # Use `DEBUG` level when `True`, else `WARNING`
) -> None:
    "Configure standard Python logging for `fastmigrate` diagnostics."
    logging.basicConfig(level=logging.DEBUG if verbose else logging.WARNING, format="%(levelname)s: %(message)s")


"""## SQLite database lifecycle

Create, inspect, back up, and dump schemas of managed SQLite databases.
"""


def create_db(
    db_path: Path, # Path to the SQLite database file (parent directories created if needed)
) -> int: # Current database version (`0` for a newly created database)
    """Create a versioned SQLite database at version `0`, or verify an existing one is versioned.

    Does nothing and returns the current version when `db_path` is already versioned; raises `sqlite3.Error` if an existing database has no `_meta` table.
    """
    db_path = Path(db_path)
    if not db_path.exists():
        db_path.parent.mkdir(parents=True, exist_ok=True)
        _ensure_meta_table(db_path)
        return 0
    return get_db_version(db_path)


def get_db_version(
    db_path: Path, # Path to a versioned SQLite database file
) -> int: # Current integer version from `_meta`
    "Read the current migration version from `db_path`'s `_meta` table."
    with _existing_db(db_path) as conn:
        row = conn.execute("SELECT version FROM _meta WHERE id = 1").fetchone()
        if row is None: raise sqlite3.Error("No version found in _meta table")
        return int(row[0])


def _existing_db(db_path: Path) -> closing[sqlite3.Connection]:
    if not Path(db_path).exists(): raise FileNotFoundError(f"Database file does not exist: {db_path}")
    return closing(sqlite3.connect(db_path))


def create_db_backup(
    db_path: Path, # Path to the SQLite database file to back up
) -> Path | None: # Path to `<db_path>.<YYYYMMDD_HHMMSS>.backup`, or `None` on failure
    """Create a consistent timestamped backup using SQLite's online `.backup` API.

    Safe even while transactions are active; removes any incomplete backup file and returns `None` on failure.
    """
    db_path = Path(db_path)
    if not db_path.exists():
        print(f"Warning: Database file does not exist: {db_path}")
        return None
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_path = Path(f"{db_path}.{timestamp}.backup")
    try: backup_path.touch(exist_ok=False)
    except OSError as e:
        print(f"Cannot create backup {backup_path}: {e}", file=stderr)
        return None
    try:
        with closing(sqlite3.connect(db_path)) as src, closing(sqlite3.connect(backup_path)) as dest:
            src.backup(dest)
    except sqlite3.Error as e:
        print(f"Error during backup: {e}")
        backup_path.unlink(missing_ok=True)
        return None
    print(f"Database backup created: {backup_path}")
    return backup_path


def get_db_schema(
    db_path: Path, # Path to the SQLite database file
) -> str: # SQL `CREATE` statements with `IF NOT EXISTS` added to tables and indexes
    "Return one statement per schema object, preserving SQL literals and trigger bodies."
    sql = "SELECT sql FROM sqlite_schema WHERE sql IS NOT NULL AND name NOT GLOB 'sqlite_*' ORDER BY rowid"
    with _existing_db(db_path) as conn:
        return ''.join(re.sub(r'^CREATE (TABLE|(?:UNIQUE )?INDEX) ', r'CREATE \1 IF NOT EXISTS ', stmt) + ';\n' for stmt, in conn.execute(sql))


"""## Migration discovery and helpers

Parse migration script filenames and discover numbered `.sql`, `.py`, and `.sh` scripts.
"""


def get_migration_scripts(
    migrations_dir: Path, # Directory containing migration scripts
) -> Dict[int, Path]: # Mapping from integer version number to script `Path`
    "Return all valid numbered migration scripts in `migrations_dir`, raising `ValueError` on duplicate versions."
    migrations_dir = Path(migrations_dir)
    migration_scripts = {}
    if not migrations_dir.exists(): return migration_scripts
    for file_path in [x for x in migrations_dir.iterdir() if x.is_file()]:
        ver = extract_version_from_filename(file_path.name)
        if ver is not None:
            if ver in migration_scripts: raise ValueError(f"Duplicate migration version {ver}: {migration_scripts[ver]} and {file_path}")
            migration_scripts[ver] = file_path
    return migration_scripts


def extract_version_from_filename(
    filename: str, # Migration filename such as `'0001-create-users.sql'`
) -> Optional[int]: # Parsed version integer, or `None` if `filename` does not match `NNNN-*.{sql,py,sh}`
    """Extract the leading 4-digit version number from a migration script filename.

    ```{python}
    assert extract_version_from_filename("0003-add-users.sql") == 3
    assert extract_version_from_filename("README.md") is None
    ```
    """
    match = re.match(r"^(\d{4})-.*\.(sql|py|sh)$", str(filename))
    return int(match.group(1)) if match else None


def ensure_versioned_db(
    db_path: Path, # Path to the SQLite database file
) -> int: # Current database version
    "Deprecated alias for `create_db`."
    warnings.warn("ensure_versioned_db is deprecated, as it has been renamed to create_db, which is functionally identical", DeprecationWarning, stacklevel=2)
    return create_db(db_path)


def create_database_backup(
    db_path: Path, # Path to the SQLite database file
) -> Path | None: # Path to the backup file, or `None` on failure
    "Deprecated alias for `create_db_backup`."
    warnings.warn("create_database_backup is deprecated, as it has been renamed to create_db_backup, which is functionally identical", DeprecationWarning, stacklevel=2)
    return create_db_backup(db_path)




def _load_user_backend(migrations_dir: Path) -> ModuleType | None:
    assert migrations_dir.exists()
    config_path = migrations_dir / "config.py"
    if not config_path.exists(): return None

    digest = hashlib.sha256(str(config_path).encode("utf-8")).hexdigest()[:12]
    module_name = f"fastmigrate_user_config_{digest}"
    spec = importlib.util.spec_from_file_location(module_name, config_path)
    if spec is None or spec.loader is None: raise ImportError(f"Unable to import config.py from {config_path}")

    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    required = ["get_connection", "ensure_meta_table", "get_version", "set_version", "execute_sql"]
    missing = [name for name in required if not hasattr(module, name)]
    if missing: raise AttributeError(f"config.py is missing required function(s): {', '.join(missing)}")

    if getattr(module, "close_connection", None) is not None: required.append("close_connection")
    for name in required:
        if not callable(getattr(module, name)): raise TypeError(f"config.py function '{name}' is not callable")
    return module


async def _maybe_await(value: Any) -> Any:
    "Await `value` if it is awaitable, otherwise return it unchanged."
    if inspect.isawaitable(value): return await value
    return value


def _run_async_blocking(coro: Coroutine[Any, Any, bool]) -> bool:
    try: asyncio.get_running_loop()
    except RuntimeError: return asyncio.run(coro)
    with ThreadPoolExecutor(1) as executor: return executor.submit(asyncio.run, coro).result()


def _ensure_meta_table(db_path: Path) -> None:
    with closing(sqlite3.connect(db_path)) as conn, conn:
        if not conn.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='_meta'").fetchone():
            conn.execute("CREATE TABLE _meta (id INTEGER PRIMARY KEY CHECK (id = 1), version INTEGER NOT NULL DEFAULT 0)")
            conn.execute("INSERT INTO _meta (id, version) VALUES (1, 0)")


def _set_db_version(db_path: Path, version: int) -> None:
    with _existing_db(db_path) as conn, conn:
        conn.execute("INSERT OR REPLACE INTO _meta (id, version) VALUES (1, ?)", (version,))


def _external(db: Any, path: Path) -> bool:
    cmd, name = (sys.executable, "Python") if path.suffix == ".py" else ("sh", "shell")
    result = subprocess.run([cmd, path, str(db)], capture_output=True)
    if not result.returncode: return True
    print(f"Error executing {name} script {path}:\n{result.stderr.decode(errors='replace')}", file=stderr)
    return False


def _pending(scripts: dict[int, Path], current: int) -> Iterator[tuple[int, Path]]:
    versions = sorted(scripts)
    pending = [v for v in versions if v > current]
    _logger.debug(f"current_version={current} migration_versions={versions} pending_versions={pending}")
    for version in pending:
        path = scripts[version]
        _logger.debug(f"apply version={version} script={path.name}")
        yield version, path
        _logger.debug(f"updated_version={version}")
    if pending: _logger.debug(f"result=success applied={len(pending)} final_version={pending[-1]}")
    else: _logger.debug(f"result=up_to_date current_version={current}")


def _failed(path: Path, applied: int) -> bool:
    print(f"Migration failed: {path}\n  • {applied} migrations applied\n  • 1 migrations failed", file=stderr)
    return False


async def _run_backend(db: Any, migrations_dir: Path, backend: ModuleType) -> bool:
    _logger.debug(f"mode=custom_backend migrations_dir={migrations_dir}")
    try: scripts = get_migration_scripts(migrations_dir)
    except ValueError as e:
        print(f"Error: {e}", file=stderr)
        return False
    conn = await _maybe_await(backend.get_connection(db))
    try:
        await _maybe_await(backend.ensure_meta_table(conn))
        current = int(await _maybe_await(backend.get_version(conn)))
        for applied, (version, path) in enumerate(_pending(scripts, current)):
            if path.suffix == ".sql":
                result = await _maybe_await(backend.execute_sql(conn, path.read_text()))
                if result is not None and not result: return _failed(path, applied)
            elif not _external(db, path): return _failed(path, applied)
            await _maybe_await(backend.set_version(conn, version))
        return True
    finally:
        if close := getattr(backend, "close_connection", None): await _maybe_await(close(conn))
