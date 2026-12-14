#!/usr/bin/env python3
"""Self-check for the Resource Governor with fake vitals, fake Docker and a fake clock.

  python3 selfcheck.py [path/to/governor.py]   (default: governor.py beside this file)

Runs against a temp GOVERNOR_DIR (never the live state). Exits 0 only if every case passes.
"""
import atexit
import contextlib
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

CANDIDATE = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(os.path.abspath(__file__)), "governor.py"))
TMP = tempfile.mkdtemp(prefix="governor-selfcheck-")
atexit.register(shutil.rmtree, TMP, ignore_errors=True)  # the temp dir goes on every exit, pass or fail
os.environ["GOVERNOR_DIR"] = TMP
os.cpu_count = lambda: 8  # fake cores 8

import importlib.machinery
spec = importlib.util.spec_from_file_location("governor_candidate", CANDIDATE,
                                              loader=importlib.machinery.SourceFileLoader("governor_candidate", CANDIDATE))
g = importlib.util.module_from_spec(spec)
with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "services.example.json")) as f, \
        open(os.path.join(TMP, "services.json"), "w") as out:
    out.write(f.read())  # the example is the registry under test
spec.loader.exec_module(g)
assert g.STATE.startswith(TMP), "GOVERNOR_DIR not honoured"

V = {"cpu": 10.0, "host": 12000.0, "docker": 4000.0}
CLOCK = [1_000_000.0]
g.now = lambda: CLOCK[0]
g.read_vitals = lambda st, cfg: (V["cpu"], V["host"])
g.docker_free_mb = lambda st, cfg: V["docker"]
SVC = {}  # fake running services {name: MB}
g.service_usage = lambda: dict(SVC)
LIVE_GOV = "python3 ~/.claude/governor/governor.py"


def call(*argv, ev=None, raw=None):
    err, out = io.StringIO(), io.StringIO()
    stdin = io.StringIO(raw if raw is not None else json.dumps(ev or {}))
    with contextlib.redirect_stderr(err), contextlib.redirect_stdout(out):
        code = g.run(list(argv), stdin)
    return code, err.getvalue() + out.getvalue()


def reset(cpu=10.0, host=12000.0, docker=4000.0):
    for f in (g.STATE, g.LOG, getattr(g, "PRIORITY", g.STATE)):
        if os.path.exists(f):
            os.remove(f)
    V.update(cpu=cpu, host=host, docker=docker)
    SVC.clear()
    CLOCK[0] += 10


def tick(s=1.0):
    CLOCK[0] += s


def log():
    with open(g.LOG) if os.path.exists(g.LOG) else io.StringIO() as f:
        return f.read()


def state():
    with open(g.STATE) as f:
        st = json.load(f)
    g.normalize(st)
    return st


def start(aid, atype):
    tick()
    return call("start", ev={"agent_id": aid, "agent_type": atype})[0]


def stop(aid):
    return call("stop", ev={"agent_id": aid})[0]


def pre(aid=None, atype=None, tool="Read", **ti):
    ev = {"tool_name": tool, "tool_input": ti}
    if aid:
        ev.update(agent_id=aid, agent_type=atype)
    return call("pre", ev=ev)


def spawn(aid, atype, sub):
    return pre(aid, atype, tool="Agent", subagent_type=sub)


def settle(**vitals):
    V.update(vitals)
    pre()
    pre()


def heavy(*args):
    return call("heavy", *args)


def acquire_as(aid, atype, label):
    """What a worker's one Bash call does: PreToolUse sees the command, then the CLI runs."""
    pre(aid, atype, tool="Bash", command=f"{LIVE_GOV} heavy acquire {label} && do-step")
    return heavy("acquire", label)[0]


PASSED = []


def case(name):
    def wrap(fn):
        fn()
        PASSED.append(name)
        print(f"ok  {name}")
        return fn
    return wrap


@case("1 allow: worker spawn allowed and logged")
def _():
    reset()
    start("P1", "dev")
    start("W1", "dev-worker")
    settle()
    code, _ = spawn("P1", "dev", "dev-worker")
    assert code == 0, code
    assert re.search(r"allow dev-worker .*state=allow", log())


@case("2 freeze: cpu 65, host < 2x budget, docker 800 deny worker spawns")
def _():
    for vitals in ({"cpu": 65}, {"host": 2000}):
        reset()
        start("P1", "dev")
        start("W1", "dev-worker")
        settle(**vitals)
        code, err = spawn("P1", "dev", "dev-worker")
        assert code == 2 and "freeze" in err, (vitals, code, err)
        assert "DENY machine in freeze" in log()
    reset()
    start("P1", "dev")
    settle(docker=800)
    code, err = spawn("P1", "dev", "dev-worker")
    assert code == 2 and "Docker VM free 800" in err, err


@case("3 memory shrink: host < agents x agent_mb stops the newest worker beyond capacity, oldest passes")
def _():
    reset()
    start("P1", "dev")
    for w in ("W1", "W2", "W3"):
        start(w, "dev-worker")
    settle(host=1300)  # 4 x 600 = 2400 > 1300 >= 600; raw-host capacity 2
    code, err = pre("W3", "dev-worker")
    assert code == 2 and "GOVERNOR STOP" in err, err
    assert pre("W1", "dev-worker")[0] == 0


@case("4 emergency is host-only; Docker pressure denies spawns and leases but stops nobody")
def _():
    reset()
    start("P1", "dev")
    start("P2", "qa")
    start("W1", "dev-worker")
    start("W2", "qa-worker")
    settle(host=500)
    assert pre("W1", "dev-worker")[0] == 2
    assert pre("W2", "qa-worker")[0] == 2
    assert pre("P1", "dev")[0] == 0
    code, err = pre("P2", "qa")
    assert code == 2 and "GOVERNOR STOP" in err, err
    settle(host=12000, docker=400)
    settle()
    for aid, t in (("W1", "dev-worker"), ("W2", "qa-worker"), ("P1", "dev"), ("P2", "qa")):
        assert pre(aid, t)[0] == 0, aid
    assert spawn("P1", "dev", "dev-worker")[0] == 2
    assert heavy("acquire", "typecheck:x")[0] == 1
    assert "reason=docker free 400MB < 512MB" in log()


@case("5 hysteresis: one emergency reading keeps allow")
def _():
    reset()
    start("P1", "dev")
    start("W1", "dev-worker")
    settle()
    V["host"] = 500
    assert pre("W1", "dev-worker")[0] == 0
    assert pre("W1", "dev-worker")[0] == 2


@case("6 capacity: 7 without lease, 1 with a fresh lease, reserve shrinks as the step uses RAM")
def _():
    cfg = g.load_config()
    st = {}
    g.normalize(st)
    V.update(cpu=10, host=4200, docker=4000)
    assert g.snapshot(st, cfg)["cap"] == 7
    st["leases"]["typecheck:a"] = {"kind": "typecheck", "t": CLOCK[0], "t0": CLOCK[0], "holder": "session", "free_at": 4200}
    assert g.snapshot(st, cfg)["cap"] == 1
    st["leases"]["typecheck:a"]["free_at"] = 12000
    V["host"] = 8500  # step already took 3500 of its 4096
    s = g.snapshot(st, cfg)
    assert round(s["res"]) == 596 and round(s["eff"]) == 7904 and s["cap"] == 11, s
    # live path: lease taken at 12000, step running, light worker spawns still allowed
    reset()
    start("P1", "dev")
    assert heavy("acquire", "typecheck:a")[0] == 0
    start("W1", "dev-worker")
    settle(host=8500)
    code, err = spawn("P1", "dev", "dev-worker")
    assert code == 0, err
    # fresh lease (free_at == host) at 5000: 600 + 4096 <= 5000 < 2 x 600 + 4096, a freeze
    reset(host=5000)
    start("P1", "dev")
    assert heavy("acquire", "typecheck:a")[0] == 0
    settle()
    assert spawn("P1", "dev", "dev-worker")[0] == 2


@case("6b reserves count 1x: fresh lease + 1 principal; light spawn allowed at 5400, denied at 4400 and 3000")
def _():
    # freeze when host < 2 x agents x agent_mb + reserves = 2 x 600 + 4096 = 5296
    for host, want in ((5400, 0), (4400, 2), (3000, 2)):
        reset(host=host)
        start("P1", "dev")
        assert heavy("acquire", "typecheck:a")[0] == 0
        settle()
        code, err = spawn("P1", "dev", "dev-worker")
        assert code == want, (host, code, err)


@case("7 lease grant rules")
def _():
    reset(host=3000)
    assert heavy("acquire", "typecheck:a")[0] == 0  # floor of one
    assert re.search(r"lease grant typecheck:a holder session held=1 host=3000 docker=4000 state=allow", log())
    V["host"] = 6000
    assert heavy("acquire", "test:b")[0] == 1
    V["host"] = 9000
    assert heavy("acquire", "test:b")[0] == 0
    settle(cpu=90)
    assert heavy("acquire", "build:c")[0] == 1
    assert "lease deny build:c reason=state shrink" in log()
    reset(host=20000)
    settle()
    assert heavy("acquire", "restore:x")[0] == 0
    assert heavy("acquire", "seed:y")[0] == 1
    assert "reason=another docker-kind lease held" in log()
    heavy("release", "restore:x")
    V["docker"] = 900
    assert heavy("acquire", "make-start:z")[0] == 1
    assert heavy("acquire", "typecheck:z")[0] == 0  # non-docker kind is fine at 900
    V["docker"] = 4000
    assert heavy("acquire", "typecheck:z")[0] == 0
    assert "lease renew typecheck:z" in log()
    assert heavy("release", "typecheck:z")[0] == 0
    assert "typecheck:z" not in state()["leases"]
    assert heavy("release", "typecheck:nope")[0] == 0
    for bad in (("acquire", "foo"), ("acquire", "typecheck:a;rm"), ("acquire",), ("bogus", "typecheck:a")):
        assert heavy(*bad)[0] == 2, bad
    assert call("heavy")[0] == 2


@case("8 TTL: expired lease removed and logged")
def _():
    reset()
    assert heavy("acquire", "typecheck:t")[0] == 0
    tick(3601)
    pre()
    assert "typecheck:t" not in state()["leases"]
    assert "lease expired typecheck:t holder session" in log()


@case("9 no runtime limit: a long-running worker is never stopped; holder recorded")
def _():
    reset()
    start("P1", "dev")
    start("W1", "dev-worker")
    assert acquire_as("W1", "dev-worker", "test:w") == 0
    assert state()["leases"]["test:w"]["holder"] == "W1"
    pre("W1", "dev-worker", tool="Bash", command=f"{LIVE_GOV} heavy acquire build:semi; echo done")
    assert heavy("acquire", "build:semi")[0] == 0 and state()["leases"]["build:semi"]["holder"] == "W1"
    heavy("release", "build:semi")
    heavy("release", "test:w")
    for _ in range(12):  # 12 x 800 s = 9600 s of work outside any lease
        tick(800)
        code, err = pre("W1", "dev-worker")
        assert code == 0, err
    assert "max_worker_runtime_s" not in g.DEFAULTS and "active_s" not in state()["running"]["W1"]


@case("10 stale by last_seen; lease holders stay live; long silence drops")
def _():
    reset()
    cfg = g.load_config()
    start("P1", "dev")
    start("W1", "dev-worker")
    start("W2", "dev-worker")
    assert acquire_as("W2", "dev-worker", "test:s") == 0
    tick(901)
    pre("P1", "dev")
    live = g.live(state(), cfg)
    assert "W1" not in live and "W2" in live and "P1" in live, live
    assert len(g.workers(state(), cfg, "dev")) == 1
    pre("W1", "dev-worker")
    assert "W1" in g.live(state(), cfg)
    tick(6 * 900 + 1)
    pre()
    assert "W1" not in state()["running"]
    assert "drop stale agent W1" in log()


@case("11 release bypass works under STOP, chained command does not")
def _():
    reset()
    start("P1", "dev")
    start("W1", "dev-worker")
    settle(host=500)
    assert pre("W1", "dev-worker", tool="Bash", command=f"{LIVE_GOV} heavy release x")[0] == 0
    assert pre("W1", "dev-worker", tool="Bash", command=f"python3 {CANDIDATE} heavy status")[0] == 0
    assert pre("W1", "dev-worker", tool="Bash", command=f"{LIVE_GOV} heavy release x; ls")[0] == 2
    assert pre("W1", "dev-worker", tool="Bash", command="python3 /tmp/evil/governor.py heavy release x")[0] == 2


@case("12 stop hook releases the agent's leases")
def _():
    reset()
    start("W1", "dev-worker")
    assert acquire_as("W1", "dev-worker", "build:w1") == 0
    stop("W1")
    assert not state()["leases"]
    assert "lease released on stop build:w1 holder W1" in log()


@case("13 state.json without last_seen loads and pre runs")
def _():
    reset()
    shape = {"running": {"a9b": {"team": "dev", "type": "dev", "worker": False, "start": CLOCK[0] - 5}},
          "reserved": [], "vitals": {"t": 0, "cpu": 0.0, "free_mb": 3990.9}, "last_raw": "emergency",
          "effective": "emergency", "baseline": {"dev": 198.3}, "adj": {"dev": 2},
          "docker": {"t": 0, "free_mb": 5788.7}}
    with open(g.STATE, "w") as f:
        json.dump(shape, f)
    assert pre("a9b", "dev")[0] == 0
    with open(g.STATE) as f:
        st = json.load(f)
    assert "adj" not in st and "baseline" not in st and st["running"]["a9b"]["last_seen"] == CLOCK[0]
    assert "ERROR" not in log()


@case("14 fail open")
def _():
    reset()
    env = dict(os.environ, GOVERNOR_DIR=TMP)
    p = subprocess.run([sys.executable, CANDIDATE, "pre"], input="not json", capture_output=True, text=True, env=env)
    assert p.returncode == 0, p
    assert call("pre", raw="[1, 2]")[0] == 0
    real = g.snapshot

    def boom(*a, **k):
        raise RuntimeError("forced")
    g.snapshot = boom
    try:
        assert pre("P1", "dev", tool="Agent", subagent_type="dev-worker")[0] == 0
        assert heavy("acquire", "typecheck:boom")[0] == 0
    finally:
        g.snapshot = real
    assert log().count("ERROR RuntimeError('forced')") == 2


@case("15 source has no per-team quota or runtime cap keys")
def _():
    with open(CANDIDATE) as f:
        src = f.read()
    for word in ("ram_per_agent_mb", "health_adj", "baseline", "max_total_workers", "max_worker_runtime_s",
                 "active_s", "quota"):
        assert word not in src, word


@case("17 lease reserve gates admission only: running workers and the holder keep running")
def _():
    reset(host=4000)
    start("P1", "dev")
    start("W1", "dev-worker")
    start("W2", "dev-worker")
    settle()
    assert acquire_as("W2", "dev-worker", "test:reserve") == 0  # floor grant, reserve 4096 > host 4000
    for _ in range(4):
        for aid in ("W1", "W2"):
            code, err = pre(aid, "dev-worker")
            assert code == 0, (aid, err)
    code, err = spawn("P1", "dev", "dev-worker")
    assert code == 2 and "shrink" in err, err  # new light spawn waits
    assert pre("W2", "dev-worker", tool="Bash", command=f"{LIVE_GOV} heavy release test:reserve")[0] == 0
    assert heavy("release", "test:reserve")[0] == 0 and not state()["leases"]
    # host falls to 700 inside the lease's reservation: budgeted, nobody stops
    start("W3", "dev-worker")
    assert acquire_as("W3", "dev-worker", "test:reserve") == 0
    settle(host=700)
    for aid in ("W3", "W2", "W1"):
        assert pre(aid, "dev-worker")[0] == 0, aid


@case("18 bypass rejects newline and CR, accepts /usr/bin/python3")
def _():
    reset()
    start("W1", "dev-worker")
    settle(host=500)
    ok = f"{LIVE_GOV} heavy release x"
    assert pre("W1", "dev-worker", tool="Bash", command=ok)[0] == 0
    assert pre("W1", "dev-worker", tool="Bash", command="/usr/bin/" + ok)[0] == 0
    for bad in (ok + "\n/tmp/evil.sh", f"{LIVE_GOV} heavy release\n/tmp/evil.sh", f"{LIVE_GOV} heavy status\nls",
                ok + "\r/tmp/evil.sh", "\n" + ok, f"/opt/python3 {LIVE_GOV[8:]} heavy release x"):
        assert pre("W1", "dev-worker", tool="Bash", command=bad)[0] == 2, repr(bad)


@case("19 label with trailing newline is a usage error")
def _():
    reset()
    assert heavy("acquire", "test:foo\n")[0] == 2
    assert heavy("acquire", "test:foo")[0] == 0


@case("20 pending_holder: cleared on deny and stop, TTL, capped, no misattribution")
def _():
    reset()
    start("W1", "dev-worker")
    assert acquire_as("W1", "dev-worker", "test:one") == 0
    pre("W1", "dev-worker", tool="Bash", command=f"echo {LIVE_GOV} heavy acquire test:two")
    V["host"] = 3000  # second lease cannot fit: denied
    assert heavy("acquire", "test:two")[0] == 1
    assert "test:two" not in state()["pending_holder"]
    V["host"] = 12000
    pre("W1", "dev-worker", tool="Bash", command=f"grep '{LIVE_GOV} heavy acquire test:three' x")
    assert "test:three" in state()["pending_holder"]
    stop("W1")
    assert not state()["pending_holder"]
    assert heavy("acquire", "test:three")[0] == 0 and state()["leases"]["test:three"]["holder"] == "session"
    reset()
    start("W2", "dev-worker")
    pre("W2", "dev-worker", tool="Bash", command=f"echo {LIVE_GOV} heavy acquire test:ttl")
    tick(121)
    pre()
    assert "test:ttl" not in state()["pending_holder"]
    for i in range(60):
        pre("W2", "dev-worker", tool="Bash", command=f"echo {LIVE_GOV} heavy acquire test:n{i}")
    assert len(state()["pending_holder"]) == 50


@case("21 worker record without last_seen gets last_seen = now, no runtime fields")
def _():
    reset()
    with open(g.STATE, "w") as f:
        json.dump({"running": {"w": {"team": "dev", "type": "dev-worker", "worker": True, "start": CLOCK[0] - 100}}}, f)
    assert pre("w", "dev-worker")[0] == 0
    rec = state()["running"]["w"]
    assert rec["last_seen"] == CLOCK[0] and "active_s" not in rec, rec


@case("22 wrong-shaped state.json is reset once with one ERROR line")
def _():
    reset()
    for bad in ("[1]", '{"running": [1]}'):
        reset()
        with open(g.STATE, "w") as f:
            f.write(bad)
        assert pre()[0] == 0 and pre()[0] == 0 and pre("P1", "dev")[0] == 0
        assert log().count("ERROR") == 1, (bad, log())
        assert isinstance(state()["running"], dict)


@case("23 CPU 95 with memory fine: nobody is stopped, new spawns and leases are denied")
def _():
    reset()
    start("P1", "dev")
    start("P2", "qa")
    for w in ("W1", "W2", "W3", "W4"):
        start(w, "dev-worker")
    settle(cpu=95)
    for aid, t in (("W4", "dev-worker"), ("W3", "dev-worker"), ("W1", "dev-worker"), ("P2", "qa"), ("P1", "dev")):
        code, err = pre(aid, t)
        assert code == 0, (aid, err)
    code, err = spawn("P1", "dev", "dev-worker")
    assert code == 2 and "shrink" in err, err
    assert heavy("acquire", "typecheck:cpu")[0] == 1
    assert "GOVERNOR STOP" not in log()


@case("24 no max_total_workers: capacity follows live CPU and RAM only")
def _():
    assert "max_total_workers" not in g.DEFAULTS
    cfg = g.load_config()
    st = {}
    g.normalize(st)
    real = os.cpu_count
    os.cpu_count = lambda: 16
    try:
        V.update(cpu=0, host=100000, docker=4000)
        assert g.snapshot(st, cfg)["cap"] == 25  # 16 x 2 x 0.8: capacity follows the machine, no fixed cap
        reset(cpu=0, host=100000)
        start("P1", "dev")
        settle()
        for i in range(14):
            code, err = spawn("P1", "dev", "dev-worker")
            assert code == 0, (i, err)
            start(f"W{i}", "dev-worker")
    finally:
        os.cpu_count = real


@case("25 shared pool: first come takes free capacity, an idle team still gets its floor of 1")
def _():
    reset(cpu=55, host=100000)  # cpu cap 8 x 2 x 0.25 = 4
    start("P1", "dev")
    start("P2", "qa")
    settle()
    for i in range(4):
        assert spawn("P1", "dev", "dev-worker")[0] == 0, i
        start(f"D{i}", "dev-worker")
    code, err = spawn("P1", "dev", "dev-worker")
    assert code == 2 and "capacity full (4/4)" in err, err
    assert spawn("P2", "qa", "qa-worker")[0] == 0  # floor
    start("Q0", "qa-worker")
    assert spawn("P2", "qa", "qa-worker")[0] == 2


@case("26 a heavy step's own growth never stops a light worker; emergency stops it, the holder survives")
def _():
    reset(host=4000)
    start("P1", "dev")
    start("H", "dev-worker")
    start("L", "dev-worker")
    settle()
    assert acquire_as("H", "dev-worker", "typecheck:grow") == 0
    settle(host=1000)
    for _ in range(3):
        assert pre("L", "dev-worker")[0] == 0
        assert pre("H", "dev-worker")[0] == 0
    settle(host=500)
    code, err = pre("L", "dev-worker")
    assert code == 2 and "emergency" in err, err
    assert pre("H", "dev-worker")[0] == 0
    assert pre("H", "dev-worker", tool="Bash", command=f"{LIVE_GOV} heavy release typecheck:grow")[0] == 0


@case("27 memory shrink keeps each team's oldest worker and the oldest up to capacity")
def _():
    reset()
    start("P1", "dev")
    start("P2", "qa")
    start("D1", "dev-worker")
    start("D2", "dev-worker")
    start("Q1", "qa-worker")
    settle(host=700)  # 5 x 600 = 3000 > 700 >= 600: shrink, capacity 1
    assert pre("D1", "dev-worker")[0] == 0
    assert pre("Q1", "qa-worker")[0] == 0  # team oldest
    assert pre("D2", "dev-worker")[0] == 2


@case("28 CPU guards: CPU never changes who stops (state or capacity)")
def _():
    # memory shrink at CPU 95: capacity from memory only (2), so D2 keeps running and D3 stops
    reset()
    start("P1", "dev")
    for w in ("D1", "D2", "D3"):
        start(w, "dev-worker")
    settle(cpu=95, host=1300)
    assert pre("D2", "dev-worker")[0] == 0
    assert pre("D3", "dev-worker")[0] == 2
    # CPU 95 with memory fine and more workers than the CPU-free capacity (12): nobody stops
    reset(cpu=95, host=100000)
    start("P1", "dev")
    for i in range(14):
        start(f"W{i}", "dev-worker")
    settle()
    for i in range(14):
        assert pre(f"W{i}", "dev-worker")[0] == 0, i


@case("29 lease holder is never stopped by memory shrink; newer non-holders are")
def _():
    reset(host=4000)
    start("P1", "dev")
    for i in range(1, 7):
        start(f"W{i}", "dev-worker")
    start("H", "dev-worker")
    start("W7", "dev-worker")
    with open(g.STATE) as f:
        st = json.load(f)
    st["leases"]["test:h"] = {"kind": "test", "t": CLOCK[0], "t0": CLOCK[0], "holder": "H", "free_at": 4000}
    with open(g.STATE, "w") as f:
        json.dump(st, f)
    settle()  # 9 agents = 5400 > 4000: shrink, capacity 6
    assert pre("H", "dev-worker")[0] == 0
    assert pre("W7", "dev-worker")[0] == 2
    assert pre("W6", "dev-worker")[0] == 0


@case("30 a reading older than 60 s cannot keep a stop state alive")
def _():
    reset()
    start("P1", "dev")
    start("W1", "dev-worker")
    settle(host=400)
    assert pre("W1", "dev-worker")[0] == 2
    V["host"] = 12000
    tick(3600)
    assert pre("W1", "dev-worker")[0] == 0


@case("31 wrong-shaped inner entries: one ERROR, then clean")
def _():
    for bad in ('{"leases": {"a": 1}}', '{"reserved": [1]}', '{"leases": {"a": {"t": 1}}}'):
        reset()
        with open(g.STATE, "w") as f:
            f.write(bad)
        for _ in range(4):
            assert pre("P1", "dev")[0] == 0
        assert log().count("ERROR") == 1, (bad, log())


@case("32 two leases granted together share one drop: a third lease is denied")
def _():
    reset(host=9200)
    assert heavy("acquire", "test:a")[0] == 0
    assert heavy("acquire", "test:b")[0] == 0  # 9200 - 4096 = 5104 >= 4096
    V["host"] = 5200  # one step used 4000
    cfg = g.load_config()
    st = state()
    assert g.used_within_leases(st, cfg, 5200) == 4000 and g.reserved_mb(st, cfg, 5200) == 4192
    assert heavy("acquire", "test:c")[0] == 1
    assert re.search(r"lease deny test:c reason=effective free 1008MB", log()), log()


@case("33 with two leases a genuine shrink still stops the newest non-holder")
def _():
    reset(host=9200)
    start("P1", "dev")
    for i in range(1, 17):
        start(f"W{i:02d}", "dev-worker")
    with open(g.STATE) as f:
        st = json.load(f)
    for label in ("test:a", "test:b"):
        st["leases"][label] = {"kind": "test", "t": CLOCK[0], "t0": CLOCK[0], "holder": "session", "free_at": 9200}
    with open(g.STATE, "w") as f:
        json.dump(st, f)
    # host 700: used capped at 2 x 4096 = 8192, stop host 8892 < 17 x 600 = 10200 -> shrink, capacity 12
    settle(host=700)
    code, err = pre("W16", "dev-worker")
    assert code == 2 and "workers over capacity" in err, err
    assert pre("W01", "dev-worker")[0] == 0


@case("34 emergency denies lease renewal and new leases, even for a holder; release still works")
def _():
    reset()
    start("P1", "dev")
    start("H", "dev-worker")
    assert acquire_as("H", "dev-worker", "test:emerg") == 0
    settle(host=400)
    assert acquire_as("H", "dev-worker", "test:emerg") == 1  # renewal denied
    assert acquire_as("H", "dev-worker", "build:emerg") == 1  # new lease denied
    assert "lease deny test:emerg reason=emergency" in log()
    assert pre("H", "dev-worker")[0] == 0  # holder never stopped
    assert pre("H", "dev-worker", tool="Bash", command=f"{LIVE_GOV} heavy release test:emerg")[0] == 0
    assert heavy("release", "test:emerg")[0] == 0 and not state()["leases"]


@case("35 bad scalar state fields reset that field once with one ERROR line")
def _():
    for bad in ({"raw_t": "x"}, {"stop_effective": "bogus"}, {"last_raw": 3}, {"stop_raw_t": None},
                {"vitals": {"t": "x"}}, {"docker": 5}):
        reset()
        start("P1", "dev")
        with open(g.STATE) as f:
            st = json.load(f)
        st.update(bad)
        with open(g.STATE, "w") as f:
            json.dump(st, f)
        for _ in range(4):
            assert pre("P1", "dev")[0] == 0
            assert heavy("status")[0] == 0
        assert log().count("ERROR") == 1, (bad, log())
        assert "P1" in state()["running"]  # only the field was reset, not the state


@case("36 a drop before a lease's grant is not that lease's use")
def _():
    cfg = g.load_config()
    # A at 16000 grows to host 8000, B granted at 8000: B still owes 4096, a third lease is denied
    reset(host=16000)
    assert heavy("acquire", "test:a")[0] == 0
    V["host"] = 8000
    assert heavy("acquire", "test:b")[0] == 0
    assert g.reserved_mb(state(), cfg, 8000) >= 4096
    assert heavy("acquire", "test:c")[0] == 1
    assert "lease deny test:c reason=effective free 3904MB" in log(), log()
    # A at 12000, host 5500, B granted at 5500: reserve is B's full 4096
    reset(host=12000)
    assert heavy("acquire", "test:a")[0] == 0
    V["host"] = 5500
    assert heavy("acquire", "test:b")[0] == 0
    assert g.reserved_mb(state(), cfg, 5500) == 4096


@case("37 the stop test uses the single count: 16 agents, two leases at 9200, host 5200 -> shrink")
def _():
    reset(host=9200)
    start("P1", "dev")
    for i in range(1, 16):
        start(f"W{i:02d}", "dev-worker")
    with open(g.STATE) as f:
        st = json.load(f)
    for label in ("test:a", "test:b"):
        st["leases"][label] = {"kind": "test", "t": CLOCK[0], "t0": CLOCK[0], "holder": "session", "free_at": 9200}
    with open(g.STATE, "w") as f:
        json.dump(st, f)
    # used 4000 (not 8000): stop host 9200 < 16 x 600 = 9600 -> shrink, capacity 12
    settle(host=5200)
    code, err = pre("W15", "dev-worker")
    assert code == 2 and "workers over capacity" in err, err
    assert pre("W01", "dev-worker")[0] == 0


@case("38 a non-number lease free_at resets that value once with one ERROR line")
def _():
    reset()
    start("P1", "dev")
    with open(g.STATE) as f:
        st = json.load(f)
    st["leases"]["test:x"] = {"kind": "test", "t": CLOCK[0], "t0": CLOCK[0], "holder": "session", "free_at": "x"}
    with open(g.STATE, "w") as f:
        json.dump(st, f)
    for _ in range(4):
        assert pre("P1", "dev")[0] == 0
        assert heavy("status")[0] == 0
    assert log().count("ERROR") == 1, log()
    assert state()["leases"]["test:x"]["free_at"] is None


@case("39 an earlier lease growing past heavy_mb after a later grant never eats the later reserve")
def _():
    reset(host=16000)
    assert heavy("acquire", "test:a")[0] == 0
    V["host"] = 14000  # A used 2000
    assert heavy("acquire", "test:b")[0] == 0
    V["host"] = 8000  # A keeps growing to 8000 used; B owes its full 4096
    assert g.reserved_mb(state(), g.load_config(), 8000) == 4096
    assert heavy("acquire", "test:c")[0] == 1
    assert "lease deny test:c reason=effective free 3904MB" in log(), log()


@case("40 earlier lease expires with its memory still used: a third lease is denied")
def _():
    reset(host=16000)
    assert heavy("acquire", "test:a")[0] == 0
    V["host"] = 8000
    assert heavy("acquire", "test:b")[0] == 0
    tick(3000)
    assert heavy("acquire", "test:b")[0] == 0  # B renews
    tick(601)  # A expires (TTL), its memory stays used
    assert heavy("acquire", "test:c")[0] == 1
    assert "lease expired test:a" in log() and "lease deny test:c reason=effective free 3904MB" in log(), log()


@case("41 the stop test uses the generous count, admission the conservative one")
def _():
    reset(host=16000)
    start("P1", "dev")
    for i in range(1, 21):  # 21 agents = 12600 MB
        start(f"W{i:02d}", "dev-worker")
    with open(g.STATE) as f:
        st = json.load(f)
    st["leases"]["test:a"] = {"kind": "test", "t": CLOCK[0], "t0": CLOCK[0], "holder": "session", "free_at": 16000}
    st["leases"]["test:b"] = {"kind": "test", "t": CLOCK[0], "t0": CLOCK[0], "holder": "session", "free_at": 14000}
    with open(g.STATE, "w") as f:
        json.dump(st, f)
    settle(host=8000)
    cfg = g.load_config()
    s2 = g.snapshot(state(), cfg)
    # stop host = 8000 + 8000 = 16000 >= 12600: nobody stops; the admission count would give 8000 + 4096 = 12096 < 12600
    assert round(s2["stop_host"]) == 16000 and round(s2["eff"]) == 8000 - 4096, s2
    code, err = pre("W20", "dev-worker")
    assert code == 0, err


@case("42 priority: a denied priority request makes other new leases wait; held leases stay")
def _():
    reset(host=16000)
    assert call("priority", "set", "test:app-claim")[0] == 0
    assert heavy("acquire", "test:other-a")[0] == 0  # no priority request waiting yet
    V["host"] = 3000  # effective free < heavy_mb with one held: the priority request is denied
    code, out = heavy("acquire", "test:app-claim")
    assert code == 1 and "test:app-claim" in state()["priority_pending"], out
    V["host"] = 16000
    code, out = heavy("acquire", "test:other-b")
    assert code == 1 and "GOVERNOR: priority work waiting (test:app-claim)" in out, out
    assert heavy("acquire", "test:other-a")[0] == 0  # held lease renews, never revoked
    assert "test:other-a" in state()["leases"]
    code, out = call("status")
    assert "priority test:app-claim" in out and "waiting test:app-claim" in out, out


@case("43 priority: the matching name is granted, then others pass again; waits expire after 10 min")
def _():
    reset(host=16000)
    call("priority", "set", "test:app-claim")
    assert heavy("acquire", "test:other-a")[0] == 0
    V["host"] = 3000
    assert heavy("acquire", "test:app-claim-full")[0] == 1
    V["host"] = 16000
    assert heavy("acquire", "test:app-claim-full")[0] == 0
    assert not state()["priority_pending"]
    assert heavy("acquire", "test:other-b")[0] == 0
    reset(host=16000)
    call("priority", "set", "test:p")
    heavy("acquire", "test:x")
    V["host"] = 3000
    assert heavy("acquire", "test:p1")[0] == 1
    V["host"] = 16000
    assert heavy("acquire", "test:y")[0] == 1
    tick(601)
    assert heavy("acquire", "test:y")[0] == 0  # the priority request did not come back: its wait expired


@case("44 priority: floor of one lets a priority request in with nothing held; clear restores normal order")
def _():
    reset(host=3000)
    call("priority", "set", "typecheck:a", "test:b")
    assert heavy("acquire", "test:b-run")[0] == 0  # nothing held: floor of one
    reset(host=16000)
    call("priority", "set", "test:b")
    heavy("acquire", "test:x")
    V["host"] = 3000
    assert heavy("acquire", "test:b")[0] == 1
    V["host"] = 16000
    assert heavy("acquire", "test:y")[0] == 1
    assert call("priority", "clear")[0] == 0 and not os.path.exists(g.PRIORITY)
    assert heavy("acquire", "test:y")[0] == 0
    assert "priority none" in call("status")[1]
    assert call("priority", "set")[0] == 2 and call("priority", "set", "bad name")[0] == 2


@case("45 service need/release: an agent's declaration lives while it does; status lists needed and idle")
def _():
    reset()
    SVC.update({"search": 1500.0, "db": 900.0})
    start("P1", "dev")
    pre("P1", "dev", tool="Bash", command=f"{LIVE_GOV} service need db dev:claim")
    code, out = call("service", "need", "db", "dev:claim")
    assert code == 0 and state()["needs"]["db"]["dev:claim"]["aid"] == "P1", out
    out = call("status")[1]
    assert "service db: running 900MB, needed by dev:claim" in out, out
    assert "service search: running 1500MB, idle" in out and "make stop-search" in out, out
    assert call("service", "release", "db", "dev:claim")[0] == 0
    assert "service db: running 900MB, idle" in call("status")[1]
    pre("P1", "dev", tool="Bash", command=f"{LIVE_GOV} service need search dev:claim")
    call("service", "need", "search", "dev:claim")
    stop("P1")  # the agent ends: its declarations go with it
    assert not state()["needs"]["search"] and "service search: running 1500MB, idle" in call("status")[1]
    assert call("service", "need", "no-such", "x")[0] == 2 and call("service", "need", "ledger")[0] == 2
    assert call("service", "stop", "ledger", "x")[0] == 2


@case("46 service idle: a memory denial names idle services, their MB and stop command; needed ones are not named")
def _():
    reset(host=16000)
    SVC.update({"search": 1500.0, "ledger": 3200.0, "web-dev": 400.0})
    call("service", "need", "web-dev", "qa:ui")  # session declaration
    assert heavy("acquire", "test:a")[0] == 0
    V["host"] = 3000
    code, out = heavy("acquire", "test:b")
    assert code == 1 and "effective free" in out, out
    assert "ledger 3200MB (ledger/docker: docker compose down" in out, out
    assert "search 1500MB (example-app: make stop-search)" in out and "web-dev" not in out, out
    assert out.index("ledger 3200MB") < out.index("search 1500MB")  # biggest first
    call("service", "need", "db", "qa:db")
    SVC.update({"api": 900.0, "db": 3000.0})
    code, out = heavy("acquire", "test:b")
    assert code == 1 and "api" not in out and "search 1500MB" in out, out  # make down would stop the needed db
    assert "service api: running 900MB, idle but its stop also stops a needed service" in call("status")[1]
    tick(3601)  # the session's declaration lapses after heavy_ttl_s
    assert "service web-dev: running 400MB, idle" in call("status")[1]
    reset(host=16000)
    SVC.update({"search": 1500.0})
    call("priority", "set", "test:p")
    heavy("acquire", "test:x")
    V["host"] = 3000
    heavy("acquire", "test:p")
    V["host"] = 16000
    code, out = heavy("acquire", "test:y")  # a priority wait is not a memory denial: no service hint
    assert code == 1 and "idle services" not in out, out


@case("47 service stop scope: make down also stops search, so it is never offered while search is declared")
def _():
    reset(host=16000)
    SVC.update({"search": 1500.0, "db": 3000.0, "cache": 10.0, "api": 900.0, "ledger": 2000.0})
    call("service", "need", "search", "qa:search")
    heavy("acquire", "test:a")
    V["host"] = 3000
    code, out = heavy("acquire", "test:b")
    assert code == 1 and "ledger 2000MB" in out and "make down" not in out, out
    st_out = call("status")[1]
    assert "service db: running 3000MB, idle but its stop also stops a needed service" in st_out, st_out


@case("48 service output that runs docker stats happens after state.lock is released")
def _():
    reset(host=16000)
    SVC.update({"search": 1500.0})
    held = []

    def usage_checks_lock():
        import fcntl as f
        with open(g.LOCK, "a") as lk:
            try:
                f.flock(lk, f.LOCK_EX | f.LOCK_NB)  # a separate open file: fails while main() holds the lock
                f.flock(lk, f.LOCK_UN)
                held.append(False)
            except OSError:
                held.append(True)
        return dict(SVC)
    g.service_usage = usage_checks_lock
    try:
        out = call("status")[1]
        heavy("acquire", "test:a")
        V["host"] = 3000
        out += heavy("acquire", "test:b")[1]
    finally:
        g.service_usage = lambda: dict(SVC)
    assert "service search: running 1500MB, idle" in out and "search 1500MB (example-app: make stop-search)" in out, out
    assert len(held) == 2 and not any(held), held


@case("49 no services.json: no services, service need exits 2, status exits 0; unreadable JSON logs an ERROR")
def _():
    reset()
    keep, path = g.SERVICES, g.SERVICES_FILE
    try:
        g.SERVICES_FILE = os.path.join(TMP, "missing.json")
        assert g.load_services() == {} and "ERROR" not in log()
        g.SERVICES = {}
        code, out = call("service", "need", "x", "y")
        assert code == 2 and "none configured" in out, out
        assert call("status")[0] == 0
        bad = os.path.join(TMP, "bad.json")
        with open(bad, "w") as f:
            f.write("{not json")
        g.SERVICES_FILE = bad
        assert g.load_services() == {} and log().count("ERROR services.json unreadable") == 1
        g.load_services()
        assert log().count("ERROR services.json unreadable") == 1  # once per version of the file, not per call
        with open(bad, "w") as f:
            json.dump({"ok": {"containers": ["c"]}, "web": {"port": 3000, "stops": ["web"]}, "bad name": {"port": 1},
                       "str": "x", "num": {"containers": 5}, "nums": {"containers": [1]}, "chars": {"containers": "x"},
                       "stops5": {"containers": ["c"], "stops": 5}, "portstr": {"port": "3000"}, "portbool": {"port": True},
                       "none": {"repo": "r"}}, f)
        assert g.load_services() == {"ok": {"containers": ["c"], "repo": "", "stop": "", "start": ""},
                                     "web": {"port": 3000, "stops": ["web"], "repo": "", "stop": "", "start": ""}}
        assert log().count("left out") == 9, log()
        g.load_services()
        assert log().count("left out") == 9  # logged once for this version
    finally:
        g.SERVICES, g.SERVICES_FILE = keep, path


@case("50 services.json: an empty stops list is left out; an empty containers list counts only beside a port")
def _():
    reset()
    keep, path = g.SERVICES, g.SERVICES_FILE
    try:
        g.SERVICES_FILE = os.path.join(TMP, "empty-lists.json")
        with open(g.SERVICES_FILE, "w") as f:
            json.dump({"stops0": {"containers": ["c"], "stops": []}, "empty": {"containers": []},
                       "web": {"port": 3000, "containers": []}}, f)
        assert list(g.load_services()) == ["web"], g.load_services()
        assert "'stops0' left out" in log() and "'empty' left out" in log(), log()
    finally:
        g.SERVICES, g.SERVICES_FILE = keep, path


print(f"selfcheck: {len(PASSED)}/{len(PASSED)} passed ({CANDIDATE})")
sys.exit(0)  # any failing case raised before this line
