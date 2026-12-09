"""When the Parquet index was last rebuilt, and whether the last attempt failed.

One small JSON file beside the index (``data/archive_index.status.json``),
written by two hands and read by a third:

* ``build_index.py`` writes ``last_success`` when it saves an index, and clears
  any recorded failure, because a good rebuild is the only thing that makes the
  index current again.
* the nightly's ``rebuild_index`` leg (``matter/sync.py``) writes
  ``last_failure`` when the build times out, exits non-zero or cannot start.
  build_index.py cannot record its own timeout: the leg kills it with SIGKILL.
* ``site/generate.py`` reads it, and when the last attempt failed puts an
  "index last rebuilt on <date>" note on the home page instead of publishing
  the old numbers as if they were today's (issue #32, 5 to 8 Dec 2026).

Standard library only, like the rest of this package: the nightly runs it
under the launchd interpreter, which has no pandas.
"""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

STATUS_SUFFIX = ".status.json"


def status_path(index_path) -> Path:
    """data/archive_index.parquet -> data/archive_index.status.json"""
    index_path = Path(index_path)
    return index_path.with_name(index_path.stem + STATUS_SUFFIX)


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _parse(value) -> datetime | None:
    if not value:
        return None
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def _int(value, default=0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def read(index_path) -> dict:
    """The status, or {} when there is none or it will not parse.

    Unreadable is treated as unknown, never as an error: this file decides
    whether a note appears on a page, and a page must still build without it.
    """
    try:
        data = json.loads(status_path(index_path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write(index_path, data: dict) -> None:
    path = status_path(index_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temp = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.",
                                    suffix=".tmp")
    try:
        # mkstemp makes 0600; the status file keeps the mode a plain write
        # would give it (the umask's), like the index it describes, for the
        # site build and anything else that reads it.
        umask = os.umask(0)
        os.umask(umask)
        os.chmod(temp, 0o666 & ~umask)
        with os.fdopen(handle, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, sort_keys=True)
            fh.write("\n")
        os.replace(temp, path)
    except BaseException:
        Path(temp).unlink(missing_ok=True)
        raise


def record_success(index_path, **details) -> dict:
    """A good rebuild: stamp it and clear any failure it supersedes."""
    data = read(index_path)
    data["last_success"] = {"at": _now(), **details}
    data.pop("last_failure", None)
    _write(index_path, data)
    return data


def record_failure(index_path, reason: str) -> dict:
    """A failed attempt. `since` is the first failure after the last success,
    so a run of bad nights reads as one outage rather than only the latest."""
    data = read(index_path)
    previous = data.get("last_failure") if isinstance(data.get("last_failure"), dict) else {}
    now = _now()
    data["last_failure"] = {
        "at": now,
        "since": previous.get("since") or now,
        "reason": str(reason)[:300],
        "attempts": _int(previous.get("attempts")) + 1,
    }
    _write(index_path, data)
    return data


@dataclass(frozen=True)
class Staleness:
    """The index is behind: its last good rebuild, and the outage since."""
    last_rebuilt: datetime | None
    failing_since: datetime
    last_attempt: datetime
    reason: str
    attempts: int

    def as_dict(self) -> dict:
        def iso(moment):
            return moment.astimezone(timezone.utc).isoformat().replace("+00:00", "Z") \
                if moment else None
        return {"last_rebuilt": iso(self.last_rebuilt),
                "failing_since": iso(self.failing_since),
                "last_attempt": iso(self.last_attempt),
                "reason": self.reason, "attempts": self.attempts}


def staleness(index_path) -> Staleness | None:
    """None when the index is current; otherwise what the stale note says.

    Stale means: a failure is recorded and no success has been recorded since.
    The last good rebuild comes from the status file, or, for an index built
    before this file existed, from the index file's own modified time.
    """
    data = read(index_path)
    failure = data.get("last_failure")
    if not isinstance(failure, dict):
        return None
    last_attempt = _parse(failure.get("at"))
    if last_attempt is None:
        return None
    success = data.get("last_success") if isinstance(data.get("last_success"), dict) else {}
    last_rebuilt = _parse(success.get("at"))
    if last_rebuilt is None:
        try:
            last_rebuilt = datetime.fromtimestamp(Path(index_path).stat().st_mtime,
                                                  tz=timezone.utc)
        except OSError:
            last_rebuilt = None
    if last_rebuilt is not None and last_rebuilt >= last_attempt:
        return None
    return Staleness(
        last_rebuilt=last_rebuilt,
        failing_since=_parse(failure.get("since")) or last_attempt,
        last_attempt=last_attempt,
        reason=str(failure.get("reason") or "unknown"),
        attempts=_int(failure.get("attempts"), 1),
    )
