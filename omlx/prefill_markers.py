"""Request-boundary markers for correlating a GPU capture with a request.

Enabled only when ``OMLX_PREFILL_MARKERS=<path>`` is set; otherwise every call is
a dict lookup and returns. Each line is

    <CLOCK_REALTIME epoch nanoseconds> <name> [key=value ...]

CLOCK_REALTIME is the domain an Instruments / xctrace trace lives in: the trace's
``start-date`` plus its relative nanosecond timestamps map onto it directly, so a
capture can be cut to one request without guessing which GPU burst is which.

Deliberately lightweight: no ``mx.eval``, no GPU wait, no change to chunking or
scheduling. This is a diagnostic switch, not a behaviour variant.
"""

import os
import time

_path: str | None = None
_loaded = False


def _enabled_path() -> str | None:
    global _path, _loaded
    if not _loaded:
        _path = os.environ.get("OMLX_PREFILL_MARKERS") or None
        _loaded = True
    return _path


def mark(name: str, **fields: object) -> None:
    """Append one timestamped marker line; no-op unless enabled."""
    path = _enabled_path()
    if not path:
        return
    extra = "".join(f" {k}={v}" for k, v in fields.items())
    try:
        with open(path, "a") as f:
            f.write(f"{time.time_ns()} {name}{extra}\n")
    except OSError:
        # Markers are diagnostics: never let them break a request.
        pass
