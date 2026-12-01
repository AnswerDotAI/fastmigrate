"Structured, versioned database migrations for SQLite and custom Python backends."

__version__ = "0.5.4"

from .core import *

# Optional: recreate_table depends on apswutils, which is not required for the core runner.
try: from .migrations import *
except Exception:  # pragma: no cover
    def recreate_table(*args, **kwargs):  # type: ignore
        raise ImportError("fastmigrate.recreate_table requires the optional 'apswutils' dependency")
