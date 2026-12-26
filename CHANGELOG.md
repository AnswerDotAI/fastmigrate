# Release Notes

<!-- do not remove -->

## 0.5.6

### Bug Fixes

- Preserve referencing rows when recreating SQLite tables ([#33](https://github.com/AnswerDotAI/fastmigrate/pull/33)), thanks to [@jph00](https://github.com/jph00)


## 0.5.5

### Bug Fixes

- Reject duplicate migration versions before opening the database ([#32](https://github.com/AnswerDotAI/fastmigrate/pull/32)), thanks to [@jph00](https://github.com/jph00)


## 0.5.4

### New Features

- Use star re-exports in __init__.py, adopt setup-uv in CI, and migrate docs to fastship ([#30](https://github.com/AnswerDotAI/fastmigrate/pull/30)), thanks to [@jph00](https://github.com/jph00)

### Bug Fixes

- Preserve SQL literals during schema enrollment ([#31](https://github.com/AnswerDotAI/fastmigrate/pull/31)), thanks to [@jph00](https://github.com/jph00)


## 0.5.3

### New Features

- Add `arun_migrations`, the awaitable form of `run_migrations` ([#29](https://github.com/AnswerDotAI/fastmigrate/pull/29)), thanks to [@jph00](https://github.com/jph00)


## 0.5.2

- Clean up tests/style


## 0.5.0

## Enhancements

- Add support for database-independent migrations via ``migrations/config.py`` backend adapters (sync or async).
- ``run_migrations`` now delegates SQL execution and version bookkeeping to the adapter when present.


## 0.4.1

- fastship

## 0.4.0

- Add `fastmigrate_enroll_db` command to CLI
- Simplify and enhance errors messages and UI copy

## 0.3.0

### Enhancements

- Update CLI interface to use separate executables, not subcommands.
  (This is a breaking change in the CLI so I'm bumping the minor
  version number, even though we're still under major version 0. The
  API is not changed.)

## 0.2.5

### Bug fixes

- if the CLI is called with `--backup`, and the backup fails, then the
  command fails

### Enhancements

- backup operation uses SQLite's backup API, so it no longer requires
  the sqlite3 command line tool to be installed
  
- API now takes `Path` objects as well as `str` objects, which also
  enables path completion
