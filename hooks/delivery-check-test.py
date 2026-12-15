#!/usr/bin/env python3
"""Self-check for delivery-check.py: temp project bus, temp state, temp Governor dir (never the live ones).

  python3 delivery-check-test.py [path/to/delivery-check.py]   exit 0 only if every case passes
"""
import atexit
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

HOOK = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(os.path.abspath(__file__)), "delivery-check.py"))
TMP = os.path.realpath(tempfile.mkdtemp(prefix="delivery-check-test-"))
atexit.register(shutil.rmtree, TMP, ignore_errors=True)  # the temp dir goes on every exit, pass or fail
GOV = os.path.join(TMP, "gov")
STATE = os.path.join(TMP, "state.json")
os.makedirs(GOV)
PROJ = {n: os.path.join(TMP, n) for n in ("a", "b")}
for d in PROJ.values():
    os.makedirs(os.path.join(d, ".triad"))
NOBUS = os.path.join(TMP, "nobus")
os.makedirs(NOBUS)


def bus(p):
    return os.path.join(PROJ[p], ".triad", "bus.jsonl")


def post(p, typ, feature="f"):
    with open(bus(p), "a") as f:
        f.write(json.dumps({"sender": "QA", "type": typ, "target": "Dev", "feature": feature, "content": "x"}) + "\n")


def hook(event, cwd, **extra):
    ev = {"hook_event_name": event, "cwd": cwd, "session_id": "S", **extra}
    r = subprocess.run([sys.executable, HOOK], input=json.dumps(ev), capture_output=True, text=True,
                       env={**os.environ, "DELIVERY_CHECK_STATE": STATE, "GOVERNOR_DIR": GOV}, timeout=20)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout) if r.stdout.strip() else None


def blocks(out):
    return bool(out) and out.get("decision") == "block" and "DELIVERY CHECK" in out["reason"]


def fresh(live_agent=False):
    for p in PROJ:
        open(bus(p), "w").write(json.dumps({"sender": "Dev", "type": "HANDOFF", "feature": "earlier"}) + "\n")
    for f in (STATE, STATE + ".lock"):
        if os.path.exists(f):
            os.remove(f)
    running = {"x": {"last_seen": time.time()}} if live_agent else {}
    json.dump({"running": running, "leases": {}}, open(os.path.join(GOV, "state.json"), "w"))
    for p in PROJ:
        hook("SubagentStart", PROJ[p], agent_type="product", agent_id="own")  # session S owns both buses
        assert hook("Stop", PROJ[p]) is None  # first look: baseline, history never alarms


def age(p, s=1560):
    st = json.load(open(STATE))
    st["buses"][bus(p)]["last_check"] = time.time() - s
    json.dump(st, open(STATE, "w"))


PASSED = []


def case(name):
    def wrap(fn):
        fn()
        PASSED.append(name)
        print(f"ok  {name}")
    return wrap


@case("1 new verdict: SubagentStop records it, main Stop blocks once, then quiet; INFO never triggers")
def _():
    fresh()
    post("a", "INFO")
    assert hook("SubagentStop", PROJ["a"], agent_type="qa", agent_id="q") is None
    post("a", "REJECT")
    out = hook("SubagentStop", PROJ["a"], agent_type="qa", agent_id="q")
    assert out and "DELIVERY CHECK" in out["systemMessage"], out
    assert hook("Stop", PROJ["a"], agent_id="sub") is None  # a sub-agent's Stop never delivers
    assert blocks(hook("Stop", PROJ["a"]))
    assert hook("Stop", PROJ["a"]) is None


@case("2 UserPromptSubmit delivers a due check as context")
def _():
    fresh()
    post("a", "HANDOFF")
    out = hook("UserPromptSubmit", PROJ["a"])
    assert "DELIVERY CHECK" in out["hookSpecificOutput"]["additionalContext"], out


@case("3 no bus, no check; checks stay per bus")
def _():
    fresh(live_agent=True)
    age("a")
    assert hook("Stop", NOBUS) is None
    assert blocks(hook("Stop", PROJ["a"]))  # 26 min with live work, on its own bus
    post("a", "REJECT")
    hook("SubagentStop", PROJ["a"], agent_type="qa", agent_id="q")
    assert hook("Stop", PROJ["b"]) is None  # project b never gets a's check
    assert blocks(hook("Stop", PROJ["a"]))


@case("4 26 min without live work stays quiet")
def _():
    fresh(live_agent=False)
    age("a")
    assert hook("Stop", PROJ["a"]) is None


@case("5 delivery-lead run covers what was on the bus at its start")
def _():
    fresh()
    post("a", "REJECT")
    hook("SubagentStop", PROJ["a"], agent_type="qa", agent_id="q")  # due
    hook("SubagentStart", PROJ["a"], agent_type="delivery-lead", agent_id="dl")
    assert hook("SubagentStop", PROJ["a"], agent_type="delivery-lead", agent_id="dl") is None
    assert hook("Stop", PROJ["a"]) is None  # answered by that run


@case("6 order 1: verdict posted during the run, delivery-lead stops, QA stops: still raised")
def _():
    fresh()
    hook("SubagentStart", PROJ["a"], agent_type="delivery-lead", agent_id="dl")
    post("a", "REJECT")
    assert hook("SubagentStop", PROJ["a"], agent_type="delivery-lead", agent_id="dl") is None
    out = hook("SubagentStop", PROJ["a"], agent_type="qa", agent_id="q")
    assert out and "REJECT" in out["systemMessage"], out
    assert blocks(hook("Stop", PROJ["a"]))


@case("7 order 2: verdict during the run, QA stops, delivery-lead stops, main Stop: still raised")
def _():
    fresh()
    hook("SubagentStart", PROJ["a"], agent_type="delivery-lead", agent_id="dl")
    time.sleep(0.01)
    post("a", "REJECT")
    hook("SubagentStop", PROJ["a"], agent_type="qa", agent_id="q")
    assert hook("SubagentStop", PROJ["a"], agent_type="delivery-lead", agent_id="dl") is None
    assert blocks(hook("Stop", PROJ["a"]))


@case("8 delivery-lead stop with no recorded start covers nothing (one extra check)")
def _():
    fresh()
    post("a", "REJECT")
    hook("SubagentStop", PROJ["a"], agent_type="delivery-lead", agent_id="dl")
    assert blocks(hook("Stop", PROJ["a"]))


@case("9 bad input and concurrent runs leave valid state")
def _():
    fresh()
    r = subprocess.run([sys.executable, HOOK], input="nope", capture_output=True, text=True,
                       env={**os.environ, "DELIVERY_CHECK_STATE": STATE, "GOVERNOR_DIR": GOV})
    assert r.returncode == 0 and not r.stdout
    post("a", "REJECT")
    ev = json.dumps({"hook_event_name": "SubagentStop", "cwd": PROJ["a"], "agent_type": "qa", "agent_id": "q"})
    env = {**os.environ, "DELIVERY_CHECK_STATE": STATE, "GOVERNOR_DIR": GOV}
    procs = [subprocess.Popen([sys.executable, HOOK], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env=env)
             for _ in range(8)]
    outs = [p.communicate(ev)[0] for p in procs]
    assert sum(1 for o in outs if o.strip()) == 1, outs  # raised exactly once
    json.load(open(STATE))
    assert not [f for f in os.listdir(TMP) if f.startswith(".delivery-check.")]


@case("10 the check goes only to sessions that run triad agents on the bus; others in the project are left alone")
def _():
    fresh()
    hook("SubagentStart", PROJ["a"], agent_type="qa", agent_id="q", session_id="S")
    hook("SubagentStart", PROJ["a"], agent_type="Explore", agent_id="e", session_id="T")  # not a triad agent
    post("a", "REJECT")
    hook("SubagentStop", PROJ["a"], agent_type="qa", agent_id="q", session_id="S")
    assert hook("Stop", PROJ["a"], session_id="T") is None
    assert hook("UserPromptSubmit", PROJ["a"], session_id="T") is None
    assert blocks(hook("Stop", PROJ["a"], session_id="S"))  # still pending for its owner
    assert hook("Stop", PROJ["a"], session_id="S") is None
    post("b", "REJECT")
    hook("SubagentStop", PROJ["b"], agent_type="qa", agent_id="q")
    assert hook("Stop", PROJ["b"], session_id="U") is None  # an unowned session never gets it
    assert blocks(hook("Stop", PROJ["b"], session_id="S"))


print(f"delivery-check-test: {len(PASSED)}/{len(PASSED)} passed ({HOOK})")
sys.exit(0)  # any failing case raised before this line
