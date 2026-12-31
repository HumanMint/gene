"""The production-action log."""

import datetime as dt
import fcntl
import json
import os
import time
from pathlib import Path

ZONE = 'America/Los_Angeles'
LOG_MAX = 1 << 20  # bytes; past this the log keeps its newest half
clock = time.time


def local(now=None):
    """The wall-clock time in ZONE, or None when the clock or the zone is unknown."""
    try:
        from zoneinfo import ZoneInfo
        return dt.datetime.fromtimestamp(clock() if now is None else now, ZoneInfo(ZONE))
    except Exception:  # A missing zone database, an unreadable clock.
        return None


def record(path, action, *, actor, trigger, reason, outcome, before=None, after=None,
           started=None, restart_s=None, exception=None, **extra):
    """Append one production action. Never put secrets or member content in any field."""
    now = clock()
    moment = local(now)
    row = {'at': moment.isoformat() if moment else dt.datetime.fromtimestamp(now, dt.timezone.utc).isoformat(),
           'tz': ZONE if moment else 'UTC (zone unavailable)', 'actor': actor, 'trigger': trigger,
           'action': action, 'reason': reason, 'before': before, 'after': after,
           'duration_s': None if started is None else round(now-started, 1),
           'restart_s': None if restart_s is None else round(restart_s, 1),
           'outcome': outcome, 'exception': exception or None} | extra
    append(Path(path), json.dumps(row, sort_keys=True))


def append(path, line):
    """One line, under the log's lock; past LOG_MAX the oldest lines go, so the log stays bounded."""
    while True:
        with open(path, 'a') as log:
            os.fchmod(log.fileno(), 0o600)
            fcntl.flock(log, fcntl.LOCK_EX)
            try:
                if os.fstat(log.fileno()).st_ino != os.stat(path).st_ino:
                    continue  # Trimmed meanwhile: write to the file that is there now.
            except FileNotFoundError:
                continue
            log.write(line+'\n')
            log.flush()
            if log.tell() > LOG_MAX:
                trim(path)
            return


def trim(path):
    lines = Path(path).read_bytes().splitlines(keepends=True)
    kept, size = [], 0
    for line in reversed(lines):
        if size+len(line) > LOG_MAX // 2:
            break
        kept.append(line)
        size += len(line)
    temporary = path.with_name(path.name+'.tmp')
    with open(temporary, 'wb') as out:
        os.fchmod(out.fileno(), 0o600)
        out.writelines(reversed(kept))
        out.flush()
        os.fsync(out.fileno())
    temporary.replace(path)
