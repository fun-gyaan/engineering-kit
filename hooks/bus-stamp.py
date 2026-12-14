#!/usr/bin/env python3
"""Bus stamp: adds "ts" (wall clock in the TZ environment variable, the team's agreed zone, with its UTC offset) to new lines of a triad bus (.triad/bus.jsonl).

PostToolUse on Edit, Write and Bash. Runs only when the tool touched a bus (Edit/Write file_path, or a Bash
command naming bus.jsonl). Stateless: every line after the last line that has a "ts" gets one; when no line
has a "ts" yet, only the last line does (history stays as written). Lines that are not JSON are left alone.
The file is rewritten through a temp file and a rename, and only if it did not change while being read;
otherwise it retries, then gives up quietly (the next touch stamps it). Any error exits 0.
Stamping rewrites the file, so an agent that edits the bus with its Edit tool reads it again first.
Lines written by a command that does not name bus.jsonl get the time of the next touch.
"""
import json
import os
import sys
import tempfile
import time


def now():
    return time.strftime("%Y-%m-%d %H:%M:%S %z")


def find_bus(data):
    ti = data.get("tool_input") or {}
    fp = ti.get("file_path") or ""
    if fp.endswith(os.path.join(".triad", "bus.jsonl")) and os.path.isfile(fp):
        return fp
    if data.get("tool_name") == "Bash" and "bus.jsonl" in (ti.get("command") or ""):
        d = os.path.realpath(data.get("cwd") or os.getcwd())
        while True:
            p = os.path.join(d, ".triad", "bus.jsonl")
            if os.path.isfile(p):
                return p
            if d == os.path.dirname(d):
                return None
            d = os.path.dirname(d)
    return None


def stamp_lines(lines, ts):
    """Return the stamped lines, or None when nothing needs a stamp."""
    parsed = []
    for line in lines:
        try:
            e = json.loads(line)
        except ValueError:
            e = None
        parsed.append(e if isinstance(e, dict) else None)
    last = max((i for i, e in enumerate(parsed) if e and "ts" in e), default=None)
    todo = range(last + 1, len(lines)) if last is not None else range(len(lines) - 1, len(lines))
    out, changed = list(lines), False
    for i in todo:
        e = parsed[i]
        if e is not None and "ts" not in e:
            out[i] = json.dumps({"ts": ts, **e}, ensure_ascii=False)
            changed = True
    return out if changed else None


def stamp(bus, ts=None):
    for _ in range(3):
        before = os.stat(bus)
        with open(bus, encoding="utf-8") as f:
            text = f.read()
        lines = text.split("\n")
        tail = lines.pop() if lines and lines[-1] == "" else None
        new = stamp_lines([l for l in lines], ts or now()) if lines else None
        if new is None:
            return False
        body = "\n".join(new) + ("\n" if tail is not None else "")
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(bus), prefix=".bus.")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(body)
        os.chmod(tmp, before.st_mode & 0o777)
        # ponytail: size+mtime check, not a lock; an append landing in the microseconds before the rename
        # is lost. Add a shared bus lock if that ever shows up.
        now = os.stat(bus)
        if (now.st_size, now.st_mtime_ns) == (before.st_size, before.st_mtime_ns):
            os.replace(tmp, bus)
            return True
        os.unlink(tmp)  # another writer appended meanwhile: read again
    return False


if __name__ == "__main__":
    try:
        bus = find_bus(json.load(sys.stdin))
        if bus:
            stamp(bus)
    except Exception:
        pass
