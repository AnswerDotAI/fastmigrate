r"""Core migration runner, SQLite versioning helpers, and custom backend adapter loader.

`fastmigrate` is SQLite-first by default: call `create_db` to initialize a versioned database at version `0`, then `run_migrations` (or `arun_migrations` in async apps) to apply numbered `.sql`, `.py`, and `.sh` scripts in order.

If a `config.py` file exists at the root of `migrations_dir`, `run_migrations` and `arun_migrations` use it as a backend adapter (`get_connection`, `ensure_meta_table`, `get_version`, `set_version`, `execute_sql`, optional `close_connection`) against any database without assuming SQLite or filesystem paths. Any adapter hook may be sync or async.

Database helpers raise `FileNotFoundError` when a SQLite file is missing and `sqlite3.Error` when a database is unversioned or unreadable; `get_migration_scripts` raises `ValueError` on duplicate version numbers; custom backend loading raises `ImportError`, `AttributeError`, or `TypeError` for invalid `config.py` adapters.
"""
# - order: 1
# - title: Core migration API

import asyncio, hashlib, importlib.util, inspect, logging, os, re, sqlite3, subprocess, sys, threading, warnings
from dataclasses import dataclass
from datetime import datetime
from io import StringIO
from pathlib import Path
from sys import stderr
from types import ModuleType
from typing import Any, Awaitable, Callable, Dict, Optional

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
    migrations_dir = Path(migrations_dir)
    backend = _load_user_backend(migrations_dir)
    if backend is not None:
        _logger.debug(f"db_exists={_debug_db_exists(db_path)}")
        return bool(_run_async_blocking(_run_migrations_with_backend_async(db_path, migrations_dir, backend, verbose)))

    db_path = Path(db_path)
    _logger.debug(f"mode=sqlite db={db_path} migrations_dir={migrations_dir}")
    stats = {"applied": 0, "failed": 0}

    db_exists = db_path.exists()
    _logger.debug(f"db_exists={db_exists}")
    if not db_exists:
        print(f"Error: Database file does not exist: {db_path}", file=stderr)
        print("The database file must exist before running migrations.", file=stderr)
        return False

    try: create_db(db_path)
    except sqlite3.Error:
        print(f"""Error: Cannot migrate the db at {db_path}.

This is because it is not managed by fastmigrate. Please do one of the following:

1. Create a new, managed db using `fastmigrate.create_db()` or
`fastmigrate_create_db`

2. Enroll your existing database, as described in
https://answerdotai.github.io/fastmigrate/enrolling.html""", file=stderr)
        return False

    current_version = get_db_version(db_path)
    _logger.debug(f"current_version={current_version}")
    migration_scripts = get_migration_scripts(migrations_dir)
    _logger.debug(f"migration_versions={sorted(migration_scripts)}")

    pending_migrations = {v: p for v, p in migration_scripts.items() if v > current_version}
    _logger.debug(f"pending_versions={sorted(pending_migrations)}")
    if not pending_migrations:
        _logger.debug(f"result=up_to_date current_version={current_version}")
        return True

    sorted_versions = sorted(pending_migrations.keys())
    for version in sorted_versions:
        script_path = pending_migrations[version]
        _logger.debug(f"apply version={version} script={script_path.name}")
        if not _execute_migration_script(db_path, script_path):
            stats["failed"] += 1
            print(f"Migration failed: {script_path}\n  • {stats['applied']} migrations applied\n  • {stats['failed']} migrations failed", file=stderr)
            return False
        stats["applied"] += 1
        _set_db_version(db_path, version)
        _logger.debug(f"updated_version={version}")

    _logger.debug(f"result=success applied={stats['applied']} final_version={sorted_versions[-1]}")
    return True


async def arun_migrations(
    db_path: Any,          # SQLite file path, or any database identifier understood by a custom `config.py` adapter
    migrations_dir: Path,  # Directory containing numbered migration scripts (and optional `config.py` backend adapter)
    verbose: bool = False, # Enable debug logging (equivalent to calling `setup_logging(True)`)
) -> bool: # `True` when all pending migrations succeed, `False` otherwise
    """Awaitable form of `run_migrations` for async applications.

    Custom backend hooks execute on the calling event loop; default SQLite migrations run `run_migrations` in a worker thread via `asyncio.to_thread`.
    """
    if verbose: setup_logging(True)
    migrations_dir = Path(migrations_dir)
    backend = _load_user_backend(migrations_dir)
    if backend is None: return await asyncio.to_thread(run_migrations, db_path, migrations_dir)
    _logger.debug(f"db_exists={_debug_db_exists(db_path)}")
    return bool(await _run_migrations_with_backend_async(db_path, migrations_dir, backend, verbose))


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
        conn = sqlite3.connect(db_path)
        conn.close()
        _ensure_meta_table(db_path)
        return 0
    return get_db_version(db_path)


def get_db_version(
    db_path: Path, # Path to a versioned SQLite database file
) -> int: # Current integer version from `_meta`
    "Read the current migration version from `db_path`'s `_meta` table."
    db_path = Path(db_path)
    if not db_path.exists(): raise FileNotFoundError(f"Database file does not exist: {db_path}")
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        result = conn.execute("SELECT version FROM _meta WHERE id = 1").fetchone()
        if result is None: raise sqlite3.Error("No version found in _meta table")
        return int(result[0])
    except sqlite3.OperationalError: raise sqlite3.Error("_meta table does not exist")
    except sqlite3.Error as e: raise sqlite3.Error(f"Failed to get database version: {e}")
    finally:
        if conn: conn.close()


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
    if backup_path.exists():
        print(f"Error: Backup file already exists: {backup_path}", file=stderr)
        return None
    conn = None
    backup_conn = None
    try:
        conn = sqlite3.connect(db_path)
        backup_conn = sqlite3.connect(backup_path)
        with backup_conn: conn.backup(backup_conn)
        if not backup_path.exists(): raise Exception("Backup file was not created")
        print(f"Database backup created: {backup_path}")
        return backup_path
    except Exception as e:
        print(f"Error during backup: {e}")
        if backup_path.exists():
            try:
                backup_path.unlink()
                print(f"Removed incomplete backup file: {backup_path}")
            except OSError as remove_err: print(f"Error removing incomplete backup file: {remove_err}", file=stderr)
        return None
    finally:
        if conn: conn.close()
        if backup_conn: backup_conn.close()


def get_db_schema(
    db_path: Path, # Path to the SQLite database file
) -> str: # SQL `CREATE` statements with `IF NOT EXISTS` added to tables and indexes
    "Dump the SQLite schema of `db_path` (tables, indexes, triggers, and views) via `apsw`."
    db_path = Path(db_path)
    if not db_path.exists(): raise FileNotFoundError(f"Database does not exist: {db_path}")
    from apsw import Connection
    from apsw.shell import Shell
    conn = Connection(str(db_path))
    out = StringIO()
    Shell(stdout=out, db=conn).process_command(".schema")
    sql = out.getvalue()
    if "CREATE TABLE" in sql: sql = sql.replace("CREATE TABLE", "CREATE TABLE IF NOT EXISTS")
    if "CREATE INDEX" in sql: sql = sql.replace("CREATE INDEX", "CREATE INDEX IF NOT EXISTS")
    return sql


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


def _debug_db_exists(db: Any) -> bool | str:
    "Best-effort DB presence check for debug logs."
    if isinstance(db, Path): return db.exists()
    if isinstance(db, str):
        s = db.strip()
        if "://" in s or s == ":memory:": return "unknown"
        return Path(s).exists()
    return "unknown"


@dataclass(frozen=True)
class _UserBackend:
    "Backend adapter loaded from `migrations/config.py`."
    module: ModuleType
    get_connection: Callable[[Any], Any]
    ensure_meta_table: Callable[[Any], Any]
    get_version: Callable[[Any], Any]
    set_version: Callable[[Any, int], Any]
    execute_sql: Callable[[Any, str], Any]
    close_connection: Optional[Callable] = None


def _load_user_backend(migrations_dir: Path) -> Optional[_UserBackend]:
    "Load a user backend adapter from `migrations_dir/config.py` if present."
    migrations_dir = Path(migrations_dir)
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

    backend = _UserBackend(module=module, **{k: getattr(module, k) for k in required}, close_connection=getattr(module, "close_connection", None))
    for name in required:
        if not callable(getattr(backend, name)): raise TypeError(f"config.py function '{name}' is not callable")
    if backend.close_connection is not None and not callable(backend.close_connection):
        raise TypeError("config.py function 'close_connection' is not callable")
    return backend


async def _maybe_await(value: Any) -> Any:
    "Await `value` if it is awaitable, otherwise return it unchanged."
    if inspect.isawaitable(value): return await value
    return value


def _run_async_blocking(coro: Awaitable[Any]) -> Any:
    "Run an async coroutine from sync code, using a dedicated thread if an event loop is already running."
    try: asyncio.get_running_loop()
    except RuntimeError: return asyncio.run(coro)
    result_box = {}
    err_box = {}
    def _runner() -> None:
        try: result_box["result"] = asyncio.run(coro)
        except BaseException as e: err_box["err"] = e
    t = threading.Thread(target=_runner, daemon=True)
    t.start()
    t.join()
    if "err" in err_box: raise err_box["err"]
    return result_box.get("result")


def _ensure_meta_table(db_path: Path) -> None:
    "Create the single-row `_meta` table in `db_path` if it does not exist."
    db_path = Path(db_path)
    if not db_path.exists(): raise FileNotFoundError(f"Database file does not exist: {db_path}")
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        row = conn.execute("SELECT name, sql FROM sqlite_master WHERE type='table' AND name='_meta'").fetchone()
        if row is None:
            try:
                with conn:
                    conn.execute("CREATE TABLE _meta (id INTEGER PRIMARY KEY CHECK (id = 1), version INTEGER NOT NULL DEFAULT 0)")
                    conn.execute("INSERT INTO _meta (id, version) VALUES (1, 0)")
            except sqlite3.Error as e: raise sqlite3.Error(f"Failed to create _meta table: {e}")
    except sqlite3.Error as e: raise sqlite3.Error(f"Failed to access database: {e}")
    finally:
        if conn: conn.close()


def _set_db_version(db_path: Path, version: int) -> None:
    "Set the `_meta` version row in `db_path`."
    db_path = Path(db_path)
    if not db_path.exists(): raise FileNotFoundError(f"Database file does not exist: {db_path}")
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        with conn: conn.execute("INSERT OR REPLACE INTO _meta (id, version) VALUES (1, ?)", (version,))
    except sqlite3.Error as e: raise sqlite3.Error(f"Failed to set database version: {e}")
    finally:
        if conn: conn.close()


def _execute_sql_script(db_path: Path, script_path: Path) -> bool:
    "Execute a `.sql` migration script against SQLite `db_path`."
    conn = None
    try:
        conn = sqlite3.connect(Path(db_path))
        conn.executescript(Path(script_path).read_text())
        return True
    except sqlite3.Error as e:
        print(f"Error executing SQL script {script_path}:\n  {e}", file=stderr)
        return False
    finally:
        if conn: conn.close()


def _execute_python_script(db: Any, script_path: Path) -> bool:
    "Invoke a `.py` migration script as `python <script_path> <db>`."
    try:
        subprocess.run([sys.executable, Path(script_path), str(db)], capture_output=True, check=True)
        return True
    except subprocess.CalledProcessError as e:
        print(f"Error executing Python script {script_path}:", file=stderr)
        sys.stderr.write(e.stderr.decode())
        print("", file=stderr)
        return False


def _execute_shell_script(db: Any, script_path: Path) -> bool:
    "Invoke a `.sh` migration script as `sh <script_path> <db>`."
    try:
        subprocess.run(["sh", Path(script_path), str(db)], capture_output=True, check=True)
        return True
    except subprocess.CalledProcessError as e:
        print(f"Error executing shell script {script_path}:", file=stderr)
        sys.stderr.write(e.stderr.decode())
        print("", file=stderr)
        return False


def _execute_migration_script(db_path: Path, script_path: Path) -> bool:
    "Execute a SQLite migration script based on its extension (`.sql`, `.py`, or `.sh`)."
    ext = os.path.splitext(script_path)[1].lower()
    if ext == ".sql": return _execute_sql_script(db_path, script_path)
    if ext == ".py": return _execute_python_script(db_path, script_path)
    if ext == ".sh": return _execute_shell_script(db_path, script_path)
    print(f"Unsupported script type: {script_path}", file=stderr)
    return False


async def _run_migrations_with_backend_async(db: Any, migrations_dir: Path, backend: _UserBackend, verbose: bool = False) -> bool:
    "Run migrations using a user-provided backend adapter inside one event loop."
    migrations_dir = Path(migrations_dir)
    _logger.debug(f"mode=custom_backend migrations_dir={migrations_dir}")
    stats = {"applied": 0, "failed": 0}
    try: migration_scripts = get_migration_scripts(migrations_dir)
    except ValueError as e:
        print(f"Error: {e}", file=stderr)
        return False
    _logger.debug(f"migration_versions={sorted(migration_scripts)}")
    conn = await _maybe_await(backend.get_connection(db))
    try:
        await _maybe_await(backend.ensure_meta_table(conn))
        current_version = int(await _maybe_await(backend.get_version(conn)))
        _logger.debug(f"current_version={current_version}")
        pending_migrations = {v: p for v, p in migration_scripts.items() if v > current_version}
        _logger.debug(f"pending_versions={sorted(pending_migrations)}")
        if not pending_migrations:
            _logger.debug(f"result=up_to_date current_version={current_version}")
            return True
        sorted_versions = sorted(pending_migrations.keys())
        for version in sorted_versions:
            script_path = Path(pending_migrations[version])
            _logger.debug(f"apply version={version} script={script_path.name}")
            ext = os.path.splitext(script_path.name)[1].lower()
            if ext == ".sql":
                result = await _maybe_await(backend.execute_sql(conn, script_path.read_text()))
                success = True if result is None else bool(result)
            elif ext == ".py": success = _execute_python_script(db, script_path)
            elif ext == ".sh": success = _execute_shell_script(db, script_path)
            else:
                print(f"Unsupported script type: {script_path}", file=stderr)
                success = False
            if not success:
                stats["failed"] += 1
                print(f"Migration failed: {script_path}\n  • {stats['applied']} migrations applied\n  • {stats['failed']} migrations failed", file=stderr)
                return False
            stats["applied"] += 1
            await _maybe_await(backend.set_version(conn, int(version)))
            _logger.debug(f"updated_version={version}")
        _logger.debug(f"result=success applied={stats['applied']} final_version={sorted_versions[-1]}")
        return True
    finally:
        if backend.close_connection is not None: await _maybe_await(backend.close_connection(conn))
