#!/usr/bin/env python3
"""Delivery check: makes the main session run the delivery-lead agent after every loop.

SubagentStart, SubagentStop, Stop, UserPromptSubmit (one script, all four events). Scope: the project bus found
from the hook's cwd (.triad/bus.jsonl in it or a parent); no bus, no check. State is kept per bus.
  - Owners: a session that starts a product, dev, qa, integrator or delivery-lead agent on a bus owns it
    (last 5 kept). Only owners get the check at Stop and UserPromptSubmit; other sessions in the project
    are left alone and the check stays pending for an owner (a bus with no owner yet has none to tell).
  - A check is due when .triad/bus.jsonl has a new HANDOFF, REJECT or RELEASE line since the last
    look, or 15 minutes passed since the last check while triad work runs (a live agent or a heavy
    lease in the Governor state).
  - SubagentStop only records the due check (its output never reaches the main session's model).
  - A delivery-lead run covers only what it could read: SubagentStart records the bus line count and
    time; its SubagentStop marks lines up to that count as seen and clears a due check raised before
    its start. Lines posted and checks raised during its run are still raised. A stop without a
    recorded start covers nothing (one extra check is the safe cost).
  - The main session gets the instruction: Stop blocks once with it as the reason,
    UserPromptSubmit adds it as context. A delivered check is cleared, so it never loops.
State: ~/.claude/governor/delivery-check.json (DELIVERY_CHECK_STATE overrides, for tests), read and
written under an flock on <state>.lock (temp file, then rename).
Any error fails quiet (exit 0) so the hook never blocks Claude Code.
"""
import fcntl
import json
import os
import sys
import tempfile
import time

GOV_DIR = os.environ.get("GOVERNOR_DIR") or os.path.expanduser("~/.claude/governor")
STATE = os.environ.get("DELIVERY_CHECK_STATE") or os.path.join(GOV_DIR, "delivery-check.json")
GOV_STATE = os.path.join(GOV_DIR, "state.json")
INTERVAL_S = 15 * 60
STALE_S = 900  # matches the Governor's stale_agent_s default
LOOP_TYPES = ("HANDOFF", "REJECT", "RELEASE")
OWNER_TYPES = ("product", "dev", "qa", "integrator", "delivery-lead")  # starting one makes a session a bus owner
MSG = "DELIVERY CHECK: run the delivery-lead agent now and act on its one change before continuing"


def find_bus(cwd):
    d = os.path.realpath(cwd or os.getcwd())
    while True:
        p = os.path.join(d, ".triad", "bus.jsonl")
        if os.path.isfile(p):
            return p
        if d == os.path.dirname(d):
            return None
        d = os.path.dirname(d)


def load(path, default):
    try:
        with open(path) as f:
            v = json.load(f)
        return v if isinstance(v, dict) else default
    except (OSError, ValueError):
        return default


def work_running():
    g = load(GOV_STATE, {})
    t = time.time()
    running = g.get("running") or {}
    return bool(g.get("leases")) or any(t - r.get("last_seen", 0) < STALE_S for r in running.values() if isinstance(r, dict))


def evaluate(b, bus):
    """Return the reason a check is due now for this bus, or None. Updates b (this bus's state)."""
    t = time.time()
    with open(bus, encoding="utf-8", errors="replace") as f:
        lines = f.read().splitlines()
    seen = b.get("lines")
    if not isinstance(seen, int) or seen > len(lines):
        seen = len(lines)  # first look (or bus rewritten): baseline, no alarm for history
    if not isinstance(b.get("last_check"), (int, float)):
        b["last_check"] = t
    new = []
    for line in lines[seen:]:
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if isinstance(e, dict) and e.get("type") in LOOP_TYPES:
            new.append(f"{e.get('sender')} {e.get('type')} {e.get('feature')}")
    b["lines"] = len(lines)
    reason = "new on the bus: " + "; ".join(new[-5:]) if new else None
    if not reason and t - b["last_check"] >= INTERVAL_S and work_running():
        reason = f"{(t - b['last_check']) / 60:.0f} min since the last delivery check while work runs"
    if reason:
        b["last_check"] = t
    return reason


def save(st):
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(STATE) or ".", prefix=".delivery-check.")
    with os.fdopen(fd, "w") as f:
        json.dump(st, f)
    os.replace(tmp, STATE)


def main():
    try:
        data = json.load(sys.stdin)
    except ValueError:
        data = {}
    if not isinstance(data, dict):
        return
    event = data.get("hook_event_name", "")
    bus = find_bus(data.get("cwd"))
    if not bus:
        return  # no triad bus for this session: nothing to pace
    with open(STATE + ".lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        out = decide(data, event, bus)
    if out:
        print(json.dumps(out))


def decide(data, event, bus):
    st = load(STATE, {})
    buses = st.get("buses") if isinstance(st.get("buses"), dict) else {}
    st = {"buses": buses}  # only per-bus state is kept
    b = buses.get(bus) if isinstance(buses.get(bus), dict) else {}
    buses[bus] = b
    sid = data.get("session_id")
    if event == "SubagentStart" and sid and (data.get("agent_type") or "") in OWNER_TYPES:
        b["owners"] = ([o for o in (b.get("owners") or []) if o != sid] + [sid])[-5:]
    if data.get("agent_type") == "delivery-lead" and event in ("SubagentStart", "SubagentStop"):
        runs = b.get("dl_runs") if isinstance(b.get("dl_runs"), dict) else {}
        b["dl_runs"] = runs
        aid = str(data.get("agent_id") or "unknown")
        if event == "SubagentStart":
            with open(bus, encoding="utf-8", errors="replace") as f:
                runs[aid] = {"lines": len(f.read().splitlines()), "t": time.time()}
        else:
            run = runs.pop(aid, None)
            if isinstance(run, dict):
                if not isinstance(b.get("lines"), int) or b["lines"] < run["lines"]:
                    b["lines"] = run["lines"]  # it read these; later lines stay unseen and are raised next
                pend = b.get("pending")
                if pend and (pend.get("t", 0) if isinstance(pend, dict) else 0) <= run["t"]:
                    b["pending"] = None  # raised before its start: this run answered it
                b["last_check"] = time.time()
        save(st)
        return None
    if event == "SubagentStart":
        save(st)
        return None
    reason = evaluate(b, bus)
    if reason:
        b["pending"] = {"reason": reason, "t": time.time()}
    pend = b.get("pending")
    pending = pend.get("reason") if isinstance(pend, dict) else pend
    owners = b.get("owners") or []
    mine = bool(sid) and sid in owners  # only sessions that started a triad agent on this bus
    out = None
    if pending and event == "Stop" and not data.get("agent_id") and mine:
        out = {"decision": "block", "reason": f"{MSG} ({pending})."}
    elif pending and event == "UserPromptSubmit" and mine:
        out = {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": f"{MSG} ({pending})."}}
    elif reason and event == "SubagentStop":
        out = {"systemMessage": f"{MSG} ({reason})."}  # shown to the user; the model gets it at the next Stop
    if out and event != "SubagentStop":
        b["pending"] = None
    save(st)
    return out


if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass
