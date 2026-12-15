#!/usr/bin/env python3
"""Resource Governor for a Product / Dev / QA agent triad, run by Claude Code hooks.

  governor.py pre      PreToolUse hook: allow or deny spawns, stop workers on memory exhaustion, track last_seen
  governor.py start    SubagentStart hook: register a running agent
  governor.py stop     SubagentStop hook: unregister it and release its heavy leases
  governor.py status   print vitals (host + Docker VM), capacity, leases and agents
  governor.py reset    clear state (use if counts look stuck)
  governor.py heavy acquire <kind>:<name>   exit 0 granted or renewed, 1 denied (wait), 2 usage error
  governor.py heavy release <kind>:<name>   exit 0 always
  governor.py heavy status                  print leases, exit 0
  governor.py priority set <prefix>...      priority lanes (one lease-name prefix per line in GOVERNOR_DIR/priority)
  governor.py priority clear                remove every priority lane
  governor.py service need|release <service> <agent-label>   declare which local service a live agent uses
                 (<service>: a services.json name, simulator:<udid>|simulator:booted, port:<n> or container:<name>)
  governor.py team     who works on what (also the last section of status): agents with their declarations and leases,
                       every local resource (services, simulators, dev-server ports, other containers), the team board

Heavy kinds: typecheck test build install docker-build restore make-start seed.
GOVERNOR_DIR (default: this script's directory) holds state.json, state.lock, governor.log, config.json, services.json, services.logged,
probes.json (10 s cache of the read-only ps, lsof, simctl and docker probes).
Deny = exit code 2 with the reason on stderr. Any internal error fails open (exit 0)
so a governor bug never blocks Claude Code.
"""
import copy
import fcntl
import json
import math
import os
import re
import sys
import time

HERE = os.environ.get("GOVERNOR_DIR") or os.path.dirname(os.path.abspath(__file__))
STATE = os.path.join(HERE, "state.json")
LOCK = os.path.join(HERE, "state.lock")
LOG = os.path.join(HERE, "governor.log")
CONFIG = os.path.join(HERE, "config.json")
PRIORITY = os.path.join(HERE, "priority")
SERVICES_FILE = os.path.join(HERE, "services.json")
PROBES = os.path.join(HERE, "probes.json")
PROBE_CACHE_S = 10  # ps, lsof, simctl and docker output is reused this long by every governor process
PRIORITY_WAIT_S = 600  # a denied priority request holds non-priority leases back this long

TEAMS = ("product", "dev", "qa", "integrator")
LOG_MAX_BYTES = 5 * 1024 * 1024  # governor.log rolls to governor.log.1 past this size
SEVERITY = {"allow": 0, "freeze": 1, "shrink": 2, "emergency": 3}
DEFAULTS = {
    "reserve_cpu_pct": 20,         # CPU % kept free in the CPU cap
    "agent_mb": 600,               # starting RAM price of every running agent, until a measurement replaces it
    "agent_min_mb": 100,           # bounds of the learned agent price (Claude process tree RSS per live agent)
    "agent_max_mb": 1000,
    "heavy_mb": 4096,              # starting RAM reserve per heavy lease and upper bound of the learned reserve
    "heavy_min_mb": 512,           # floor of the learned heavy reserve
    "learn_margin_pct": 25,        # safety margin on the learned heavy peak
    "heavy_ttl_s": 3600,           # lease lifetime (renew resets it); frees a dead holder's reserve, never stops anyone
    "freeze_cpu_pct": 60,          # CPU % at or above which no worker spawns (admission only)
    "shrink_cpu_pct": 85,          # CPU % above which no new spawns or leases (admission only)
    "vitals_cache_s": 2,           # host vitals cache
    "stale_agent_s": 900,          # agent silent this long and holding no lease is not counted (bookkeeping, never stops)
    "reservation_ttl_s": 120,      # spawn reservation lifetime until its SubagentStart arrives
    "docker_cache_s": 20,          # Docker VM free memory cache
    "docker_freeze_mb": 1024,      # Docker VM free below this: no Docker-kind leases, no worker spawns
    "docker_shrink_mb": 512,       # Docker VM free below this: no heavy leases at all
}
STATE_KEYS = ("running", "reserved", "leases", "pending_holder", "vitals", "docker", "last_raw", "effective",
              "raw_t", "stop_last_raw", "stop_effective", "stop_raw_t", "priority_pending", "needs", "learned")
HEAVY_KINDS = ("typecheck", "test", "build", "install", "docker-build", "restore", "make-start", "seed")
DOCKER_KINDS = ("docker-build", "restore", "make-start", "seed")
LABEL_RE = re.compile(r"(%s):[A-Za-z0-9._/-]{1,80}" % "|".join(re.escape(k) for k in HEAVY_KINDS))
ACQUIRE_RE = re.compile(r"governor\.py\s+heavy\s+acquire\s+([A-Za-z0-9._/:-]+)")
NEED_RE = re.compile(r"governor\.py\s+service\s+need\s+([A-Za-z0-9._:-]+)\s+([A-Za-z0-9._/:-]+)")
BYPASS_RE = re.compile(r"[ \t]*(?:/usr/bin/)?python3[ \t]+(\S+)[ \t]+heavy[ \t]+(release|status)([ \t]+[A-Za-z0-9._/:-]+)?[ \t]*")
# Declarable resources outside services.json: a simulator, a dev server's port, an unregistered container.
DECLARE_RE = re.compile(r"simulator:[A-Za-z0-9-]{1,64}|port:([1-9][0-9]{0,4})|container:[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
# Listening processes that count as dev servers (lsof command names); Docker Desktop's own listener is not one:
# its ports belong to containers, which are listed as containers.
DEV_CMD_RE = re.compile(r"node|[Pp]ython[0-9.]*|ruby|java|go|bun|deno|php[0-9.]*|docker-proxy|uvicorn|gunicorn|esbuild")
PENDING_MAX = 50
HYSTERESIS_MAX_AGE_S = 60
AGENT_MEASURE_S = 60      # agent price is measured at most this often, and only while no heavy lease is held
LEARN_MIN_SAMPLES = 3     # a lease teaches its peak only when this many readings fell inside its life
LEARN_PEAKS = 5           # the reserve follows the highest of the last this-many peaks per key
LEARN_KEYS_MAX = 50
BYPASS_PATHS = {os.path.realpath(os.path.expanduser("~/.claude/governor/governor.py")), os.path.realpath(__file__)}


def now():
    return time.time()


def load_config():
    cfg = dict(DEFAULTS)
    try:
        with open(CONFIG) as f:
            cfg.update(json.load(f))
    except (OSError, ValueError):
        pass
    return cfg


def log(msg):
    try:
        if os.path.getsize(LOG) > LOG_MAX_BYTES:
            with open(LOG + ".rotate.lock", "a") as lk:  # one rotation at a time; the size is read again inside
                fcntl.flock(lk, fcntl.LOCK_EX)
                if os.path.getsize(LOG) > LOG_MAX_BYTES:
                    os.replace(LOG, LOG + ".1")
    except OSError:
        pass
    with open(LOG, "a") as f:
        f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + msg + "\n")


def load_services():
    """Local services agents may need, read from services.json: {name: {...}}. Each entry has
    containers: Docker names (exact, or prefix when ending in "-"), or port: a dev server found by its listening TCP port;
    repo: where the commands run; stop/start: the project's own documented commands;
    stops (optional): every service the stop command takes down (default: the service itself).
    A missing file gives no services. Unreadable JSON gives no services and an invalid entry is left out; each
    problem is logged once per version of the file (hooks run on every tool call)."""
    try:
        with open(SERVICES_FILE) as f:
            raw = json.load(f)
        if not isinstance(raw, dict):
            raise ValueError("services.json must be a JSON object")
    except FileNotFoundError:
        return {}
    except Exception as e:
        log_services_problems([f"unreadable: {e!r}"])
        return {}

    def strs(v):
        return isinstance(v, list) and all(isinstance(x, str) and x for x in v)

    out, problems = {}, []
    for name, v in raw.items():
        ok = re.fullmatch(r"[A-Za-z0-9._-]{1,80}", name) and isinstance(v, dict) \
            and ("containers" not in v or strs(v["containers"])) \
            and ("stops" not in v or (strs(v["stops"]) and v["stops"])) \
            and ("port" not in v or (type(v["port"]) is int and 0 < v["port"] < 65536)) \
            and (v.get("containers") or "port" in v)
        if not ok:
            problems.append(f"entry {name!r} left out: needs a non-empty containers list of names or a port (int); stops, when given, a non-empty list of names")
            continue
        out[name] = {**v, **{k: str(v.get(k) or "") for k in ("repo", "stop", "start")}}
    if problems:
        log_services_problems(problems)
    return out


def log_services_problems(problems):
    """Log services.json problems once per version of the file (mtime and size), never on every hook call."""
    marker = os.path.join(HERE, "services.logged")
    try:
        st = os.stat(SERVICES_FILE)
        sig = f"{SERVICES_FILE} {st.st_mtime_ns} {st.st_size}"
        try:
            with open(marker) as f:
                if f.read() == sig:
                    return
        except OSError:
            pass
        for p in problems:
            log(f"ERROR services.json {p}")
        tmp = marker + ".tmp"
        with open(tmp, "w") as f:
            f.write(sig)
        os.replace(tmp, marker)
    except OSError:
        pass


SERVICES = load_services()


def declarable(name):
    """A services.json name, or simulator:<udid|booted>, port:<1-65535>, container:<name>."""
    m = DECLARE_RE.fullmatch(name)
    return name in SERVICES or bool(m and (m.group(1) is None or int(m.group(1)) < 65536))


def service_of_container(name):
    return next((k for k, v in SERVICES.items() for c in v.get("containers", [])
                 if name == c or (c.endswith("-") and name.startswith(c))), None)


def team_of(agent_type):
    agent_type = (agent_type or "").lower()
    if agent_type in TEAMS:
        return agent_type
    if agent_type.endswith("-worker") and agent_type[:-7] in TEAMS:
        return agent_type[:-7]
    return None


def is_worker(agent_type):
    return (agent_type or "").lower().endswith("-worker") and team_of(agent_type) is not None


def mb(v):
    return f"{v:.0f}" if v is not None else "n/a"


# ---------- vitals ----------

def read_vitals(st, cfg):
    cached = st.get("vitals")
    if cached and now() - cached["t"] < cfg["vitals_cache_s"]:
        return cached["cpu"], cached["free_mb"]
    try:
        import psutil
        cpu = psutil.cpu_percent(interval=0.1)
        free_mb = psutil.virtual_memory().available / (1024 * 1024)
    except ImportError:
        cores = os.cpu_count() or 1
        cpu = min(100.0, os.getloadavg()[0] / cores * 100)
        free_mb = None  # unknown without psutil
    st["vitals"] = {"t": now(), "cpu": cpu, "free_mb": free_mb}
    return cpu, free_mb


def docker_free_mb(st, cfg):
    """Free memory inside Docker Desktop's VM (where the local services live); None when Docker isn't running."""
    cached = st.get("docker")
    if cached and now() - cached["t"] < cfg["docker_cache_s"]:
        return cached["free_mb"]
    free = None
    try:
        import subprocess
        total = int(subprocess.run(["docker", "info", "--format", "{{.MemTotal}}"], capture_output=True, text=True, timeout=5).stdout.strip())
        out = subprocess.run(["docker", "stats", "--no-stream", "--format", "{{.MemUsage}}"], capture_output=True, text=True, timeout=10).stdout
        units = {"B": 1, "KiB": 1024, "MiB": 1024 ** 2, "GiB": 1024 ** 3}
        used = 0.0
        for line in out.splitlines():
            m = re.match(r"\s*([\d.]+)\s*([KMG]i?B|B)", line)
            if m:
                used += float(m.group(1)) * units.get(m.group(2), 1)
        free = (total - used) / (1024 * 1024)
    except Exception:
        free = None
    st["docker"] = {"t": now(), "free_mb": free}
    return free


# ---------- leases ----------

def lease_mb(l, cfg):
    """RAM reserved for one lease: the learned reserve fixed at grant (heavy_mb for leases without one)."""
    r = l.get("reserve")
    if not good_num(r):
        return cfg["heavy_mb"]
    return min(cfg["heavy_mb"], max(min(cfg["heavy_min_mb"], cfg["heavy_mb"]), r))


def good_num(v):
    """A finite, non-negative number (bool and JSON NaN/Infinity are not)."""
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v >= 0


def learn_key(label):
    """Kind plus the first two dash-separated parts of the name: test:my-app-claim -> test:my-app."""
    kind, _, name = label.partition(":")
    return kind + ":" + "-".join(name.split("-")[:2])


def heavy_reserve(st, cfg, key):
    """Reserve for a new lease: highest recent peak growth of its key plus the margin, within [heavy_min_mb, heavy_mb];
    heavy_mb while the key has no history."""
    peaks = st["learned"]["heavy"].get(key, {}).get("peaks")
    if not peaks:
        return cfg["heavy_mb"]
    return round(min(cfg["heavy_mb"], max(cfg["heavy_min_mb"], max(peaks) * (1 + cfg["learn_margin_pct"] / 100))))


def sample_leases(st, cfg, host):
    """Track each lease's peak growth (host free at grant minus host free now) on every reading."""
    if host is None:
        return
    t = now()
    for l in st["leases"].values():
        if l.get("free_at") is None:
            continue
        l["peak"] = max(l.get("peak", 0.0), l["free_at"] - host)
        if t - l.get("sample_t", l["t0"]) >= cfg["vitals_cache_s"]:
            l["samples"], l["sample_t"] = l.get("samples", 0) + 1, t


def learn_from_lease(st, cfg, label, lease):
    """At release: record the lease's peak growth for its key and log the reserve change.
    ponytail: host free is machine-wide, so other work moving at the same time blurs the peak; the margin,
    max-of-recent-peaks and the heavy_mb bound absorb it; a lease another lease ended during teaches nothing,
    since that lease's freed memory would hide this one's growth. Never raises: release must always work."""
    try:
        la = st["learned"]
        overlap = la.get("release_t", 0) > lease.get("t0", lease["t"])
        la["release_t"] = now()
        n, peak = lease.get("samples", 0), lease.get("peak")
        if overlap:
            log(f"learn skip {label}: another lease ended while it was held")
            return
        if not good_num(n) or n < LEARN_MIN_SAMPLES:
            log(f"learn skip {label}: {n} readings during the lease (needs {LEARN_MIN_SAMPLES})")
            return
        if peak is None:
            log(f"learn skip {label}: no peak recorded")
            return
        if not isinstance(peak, (int, float)) or not math.isfinite(peak):
            log(f"learn skip {label}: bad peak {peak!r}")
            return
        learn_peak(st, cfg, label, n, peak)
    except Exception as e:
        log(f"ERROR learn {label}: {e!r}, nothing learned")


def learn_peak(st, cfg, label, n, peak):
    key = learn_key(label)
    before = heavy_reserve(st, cfg, key)
    h = st["learned"]["heavy"]
    entry = h.setdefault(key, {"peaks": [], "t": 0})
    entry["peaks"] = (entry["peaks"] + [round(max(0.0, peak))])[-LEARN_PEAKS:]
    entry["t"] = now()
    while len(h) > LEARN_KEYS_MAX:
        h.pop(min(h, key=lambda k: h[k]["t"]))
    after = heavy_reserve(st, cfg, key)
    log(f"learn heavy {key} peak={entry['peaks'][-1]}MB samples={n} reserve {before}->{after}MB")


def agent_rss_mb():
    """RSS in MB of every process named claude plus all its descendants (MCP servers, shells); None if ps fails."""
    try:
        import subprocess
        out = subprocess.run(["ps", "-axo", "pid=,ppid=,rss=,comm="], capture_output=True, text=True, timeout=3).stdout
        procs = {}
        for line in out.splitlines():
            parts = line.split(None, 3)
            if len(parts) == 4:
                procs[int(parts[0])] = (int(parts[1]), int(parts[2]), os.path.basename(parts[3]))
        total = 0
        for pid, (ppid, rss, comm) in procs.items():
            p, hops = pid, 0
            while p in procs and hops < 64:
                if procs[p][2] == "claude":
                    total += rss
                    break
                p, hops = procs[p][0], hops + 1
        return total / 1024 if total else None
    except Exception:
        return None


def learn_agent_price(st, cfg):
    """Price every agent at the measured Claude RSS per live agent (+1 for the session), within
    [agent_min_mb, agent_max_mb]. Measured while no lease is held (a heavy step's processes are Claude descendants
    and already have their reserve); a change under 10% is ignored; config agent_mb stands until a measurement."""
    la = st["learned"]
    if not st["leases"] and now() - la.get("agent_t", 0) >= AGENT_MEASURE_S:
        la["agent_t"] = now()
        total = agent_rss_mb()
        if total is not None:
            n = len(live(st, cfg)) + 1
            per = total / n
            new = round(min(cfg["agent_max_mb"], max(cfg["agent_min_mb"], per)))
            old = la.get("agent_mb")
            la["agent_measured"] = round(per)
            if old is None or abs(new - old) >= 0.1 * old:
                la["agent_mb"] = new
                log(f"learn agent_mb {old if old is not None else 'config ' + str(cfg['agent_mb'])}->{new}MB "
                    f"(Claude RSS {total:.0f}MB over {n} agents)")
    if isinstance(la.get("agent_mb"), (int, float)):
        cfg["agent_mb"] = min(cfg["agent_max_mb"], max(cfg["agent_min_mb"], la["agent_mb"]))


def used_within_leases(st, cfg, host):
    """STOP test: RAM live leases have already taken from host free (generous; it only avoids needless stops):
    min(sum over leases of min(reserve_i, max(0, free_at_i - host)), max(0, max(free_at) - host)).
    The first term credits each lease only with the drop since its own grant (a drop before a grant is not
    that lease's use); the second counts one shared drop once, never once per lease."""
    marks = [(l["free_at"], lease_mb(l, cfg)) for l in st["leases"].values() if l.get("free_at") is not None]
    if host is None or not marks:
        return 0.0
    per_lease = sum(min(r, max(0.0, m - host)) for m, r in marks)
    return min(per_lease, max(0.0, max(m for m, _ in marks) - host))


def reserved_mb(st, cfg, host):
    """ADMISSION (new spawns and leases): RAM still to come for all live leases, conservative.
    At most one lease's reserve of observed growth is credited, that of the lease granted at the highest host free:
    sum(reserve_i) - min(reserve_first, max(0, max(free_at) - host)), so a lease granted later always keeps its
    full reserve whatever an earlier lease's step does."""
    marks = [(l["free_at"], lease_mb(l, cfg)) for l in st["leases"].values() if l.get("free_at") is not None]
    total = sum(lease_mb(l, cfg) for l in st["leases"].values())
    if host is None or not marks:
        return total
    top, top_r = max(marks)
    return total - min(top_r, max(0.0, top - host))


def holds_lease(st, aid):
    return any(l["holder"] == aid for l in st["leases"].values())


# ---------- capacity and state ----------

def capacity(cfg, cpu, eff):
    cores = os.cpu_count() or 4
    headroom = max(0.0, (100.0 - cpu - cfg["reserve_cpu_pct"]) / 100.0)
    cpu_cap = int(cores * 2 * headroom)
    ram_cap = int(eff / cfg["agent_mb"]) if eff is not None else cpu_cap
    return max(1, min(cpu_cap, ram_cap))


def raw_machine_state(cfg, cpu, host, agents_mb, res):
    """Host only: Docker VM pressure denies spawns and leases but never stops host agents.
    Agents count at 2x in the freeze test, lease reserves at 1x in both tests."""
    if host is not None and host < cfg["agent_mb"]:
        return "emergency"
    if cpu > cfg["shrink_cpu_pct"] or (host is not None and host < agents_mb + res):
        return "shrink"
    if cpu >= cfg["freeze_cpu_pct"] or (host is not None and host < 2 * agents_mb + res):
        return "freeze"
    return "allow"


def machine_state(st, raw, prefix=""):
    """Hysteresis: a new state takes effect only after 2 consecutive identical readings. A previous reading
    older than HYSTERESIS_MAX_AGE_S counts for nothing and cannot keep a more severe state alive."""
    t = now()
    prev_raw = st.get(prefix + "last_raw")
    eff = st.get(prefix + "effective", "allow")
    if t - st.get(prefix + "raw_t", 0) > HYSTERESIS_MAX_AGE_S:
        prev_raw = None
        eff = min(eff, raw, key=SEVERITY.get)
    st[prefix + "last_raw"], st[prefix + "raw_t"] = raw, t
    if prev_raw == raw:
        eff = raw
    st[prefix + "effective"] = eff
    return eff


# ---------- bookkeeping ----------

def normalize(st):
    """Fill defaults and drop unknown keys."""
    t = now()
    st.setdefault("running", {})
    st.setdefault("reserved", [])
    st.setdefault("leases", {})
    st.setdefault("pending_holder", {})
    st.setdefault("priority_pending", {})
    st.setdefault("needs", {})
    st.setdefault("learned", {})
    for key in [k for k in st if k not in STATE_KEYS]:
        st.pop(key)
    st["pending_holder"] = {k: v for k, v in st["pending_holder"].items() if isinstance(v, dict)}
    if not isinstance(st["priority_pending"], dict):
        st["priority_pending"] = {}
    st["priority_pending"] = {k: v for k, v in st["priority_pending"].items() if isinstance(v, (int, float))}
    if not isinstance(st["needs"], dict):
        st["needs"] = {}
    st["needs"] = {svc: {lab: n for lab, n in labs.items() if isinstance(n, dict) and isinstance(n.get("t"), (int, float))}
                   for svc, labs in st["needs"].items() if declarable(svc) and isinstance(labs, dict)}
    st["needs"] = {svc: labs for svc, labs in st["needs"].items() if labs or svc in SERVICES}  # simulator:, port:, container: go when empty
    num = (int, float)
    la = st["learned"] if isinstance(st["learned"], dict) else {}
    if not isinstance(st["learned"], dict):
        log(f"ERROR state.json bad learned {st['learned']!r}, reset")
    st["learned"] = {}
    for k, v in la.items():
        if k in ("agent_mb", "agent_measured", "agent_t", "release_t") and good_num(v):
            st["learned"][k] = v
        elif k != "heavy":
            log(f"ERROR state.json bad learned {k}={v!r}, dropped")
    heavy = la.get("heavy", {})
    if not isinstance(heavy, dict):
        log(f"ERROR state.json bad learned heavy={heavy!r}, dropped")
        heavy = {}
    st["learned"]["heavy"] = {}
    for k, v in heavy.items():
        if not (isinstance(v, dict) and isinstance(v.get("peaks"), list) and good_num(v.get("t", 0))):
            log(f"ERROR state.json bad learned heavy {k}={v!r}, dropped")
            continue
        peaks = [p for p in v["peaks"] if good_num(p)]
        if len(peaks) != len(v["peaks"]):
            log(f"ERROR state.json bad peaks for {k} {v['peaks']!r}, kept {peaks}")
        if peaks:
            st["learned"]["heavy"][k] = {"peaks": peaks[-LEARN_PEAKS:], "t": v.get("t", 0)}
    checks = {k: (lambda v: v in SEVERITY) for k in ("last_raw", "effective", "stop_last_raw", "stop_effective")}
    checks.update({k: (lambda v: isinstance(v, num)) for k in ("raw_t", "stop_raw_t")})
    checks["vitals"] = lambda v: (isinstance(v, dict) and isinstance(v.get("t"), num) and isinstance(v.get("cpu"), num)
                                  and isinstance(v.get("free_mb"), num + (type(None),)))
    checks["docker"] = lambda v: (isinstance(v, dict) and isinstance(v.get("t"), num)
                                  and isinstance(v.get("free_mb"), num + (type(None),)))
    for key, ok in checks.items():
        if key in st and not ok(st[key]):
            log(f"ERROR state.json bad field {key}={st.pop(key)!r}, reset that field")
    for r in st["running"].values():
        r.setdefault("last_seen", t)
    # shape check: anything malformed raises here, inside the caller's wrong-shape guard
    for r in st["running"].values():
        r["team"], r["worker"], float(r["start"]) + float(r["last_seen"])
    for r in st["reserved"]:
        r["team"], r["worker"], float(r["t"])
    for label, l in st["leases"].items():
        l["kind"], l["holder"], float(l["t"])
        if l.get("free_at") is not None and not good_num(l["free_at"]):
            log(f"ERROR state.json bad free_at {l['free_at']!r} for lease {label}, reset to unknown")
            l["free_at"] = None
        for k in ("reserve", "peak", "samples", "sample_t"):
            if k in l and not good_num(l[k]):
                log(f"ERROR state.json bad {k} {l.pop(k)!r} for lease {label}, dropped")


def cleanup(st, cfg):
    t = now()
    st["reserved"] = [r for r in st["reserved"] if t - r["t"] < cfg["reservation_ttl_s"]]
    for label in [k for k, l in st["leases"].items() if t - l["t"] > cfg["heavy_ttl_s"]]:
        lease = st["leases"].pop(label)
        log(f"lease expired {label} holder {lease['holder']}")
        st["learned"]["release_t"] = t  # its end can hide the growth of leases held meanwhile
    running = st["running"]
    for aid in [a for a, r in running.items() if t - r["last_seen"] > 6 * cfg["stale_agent_s"] and not holds_lease(st, a)]:
        log(f"drop stale agent {aid} ({running[aid]['type']}) - silent {t - running[aid]['last_seen']:.0f}s")
        running.pop(aid)
    pend = {k: v for k, v in st["pending_holder"].items()
            if v.get("aid") in running and t - v.get("t", 0) < cfg["reservation_ttl_s"]}
    st["pending_holder"] = pend
    st["priority_pending"] = {k: v for k, v in st["priority_pending"].items() if t - v < PRIORITY_WAIT_S}
    for svc in [k for k in st["needs"] if k not in SERVICES]:  # session-held simulator:, port:, container: end after heavy_ttl_s
        labs = {lab: n for lab, n in st["needs"][svc].items() if n.get("aid") != "session" or t - n["t"] < cfg["heavy_ttl_s"]}
        if labs:
            st["needs"][svc] = labs
        else:
            st["needs"].pop(svc)


def is_stale(st, cfg, aid, rec):
    return now() - rec["last_seen"] > cfg["stale_agent_s"] and not holds_lease(st, aid)


def live(st, cfg):
    return {a: r for a, r in st["running"].items() if not is_stale(st, cfg, a, r)}


def workers(st, cfg, team=None):
    out = [(a, r) for a, r in live(st, cfg).items() if r["worker"] and (team is None or r["team"] == team)]
    return sorted(out, key=lambda x: x[1]["start"])


def principals(st, cfg):
    return sorted([(a, r) for a, r in live(st, cfg).items() if not r["worker"]], key=lambda x: x[1]["start"])


def keep_set(st, cfg, cap):
    """Workers that survive a memory shrink: the oldest `cap` overall plus the oldest of each team (floor 1)."""
    ws = workers(st, cfg)
    keep = {a for a, _ in ws[:cap]}
    for t in TEAMS:
        team_ws = [a for a, r in ws if r["team"] == t]
        if team_ws:
            keep.add(team_ws[0])
    return keep


def snapshot(st, cfg):
    cpu, host = read_vitals(st, cfg)
    sample_leases(st, cfg, host)
    dfree = docker_free_mb(st, cfg)
    n = len(live(st, cfg))  # principals load the machine too, not only workers
    res = reserved_mb(st, cfg, host)
    eff = max(0.0, host - res) if host is not None else None
    cap = capacity(cfg, cpu, eff)
    agents_mb = max(1, n) * cfg["agent_mb"]
    state = machine_state(st, raw_machine_state(cfg, cpu, host, agents_mb, res))
    # Stopping reads memory only (CPU and reserves gate admission, never stop). Memory a live lease has used
    # within its reservation is already budgeted, so a heavy step's own growth never stops a light worker.
    stop_host = host + used_within_leases(st, cfg, host) if host is not None else None
    stop_raw = "emergency" if host is not None and host < cfg["agent_mb"] else \
        raw_machine_state(cfg, 0.0, stop_host, agents_mb, 0.0)
    stop_state = machine_state(st, stop_raw, "stop_")
    return {"cpu": cpu, "host": host, "docker": dfree, "eff": eff, "res": res, "cap": cap, "state": state,
            "stop_state": stop_state, "stop_host": stop_host, "stop_cap": capacity(cfg, 0.0, stop_host)}


def deny(msg):
    log("DENY " + msg)
    sys.stderr.write("GOVERNOR: " + msg + "\n")
    return 2


def new_record(atype, t):
    return {"team": team_of(atype), "type": atype, "worker": is_worker(atype), "start": t,
            "last_seen": t}


# ---------- hook handlers ----------

def touch(st, cfg, caller_id, caller):
    """Update last_seen for a tool call by a triad agent (re-register an unknown one)."""
    if not caller_id:
        return None
    t = now()
    rec = st["running"].get(caller_id)
    if rec is None:
        if not team_of(caller):
            return None
        rec = st["running"][caller_id] = new_record(caller, t)
        log(f"re-register {caller} {caller_id}")
        return rec
    rec["last_seen"] = t
    return rec


def on_pre(ev, st, cfg):
    tool = ev.get("tool_name", "")
    caller = ev.get("agent_type")
    caller_id = ev.get("agent_id")
    rec = touch(st, cfg, caller_id, caller)
    cmd = (ev.get("tool_input") or {}).get("command", "") if tool == "Bash" else ""

    # A lease can always be released or listed, even by a worker under GOVERNOR STOP.
    bypass = BYPASS_RE.fullmatch(cmd) if cmd and "\n" not in cmd and "\r" not in cmd else None
    if bypass and os.path.realpath(os.path.expanduser(bypass.group(1).replace("$HOME", "~"))) in BYPASS_PATHS:
        return 0
    if cmd and caller_id:
        m = ACQUIRE_RE.search(cmd)
        if m:
            st["pending_holder"][m.group(1)] = {"aid": caller_id, "t": now()}
            ph = st["pending_holder"]
            while len(ph) > PENDING_MAX:
                ph.pop(min(ph, key=lambda k: ph[k]["t"]))
        m = NEED_RE.search(cmd)
        if m:
            st["pending_holder"][f"service:{m.group(1)}:{m.group(2)}"] = {"aid": caller_id, "t": now()}

    s = snapshot(st, cfg)
    state, host = s["state"], s["host"]

    # 1. Stop workers only for real memory exhaustion (CPU and lease reserves never stop anyone).
    #    A lease holder is never stopped; emergency stops every other worker, memory shrink the newest
    #    beyond capacity (the oldest up to capacity and each team's oldest keep running).
    if rec and rec["worker"]:
        stop_state = s["stop_state"]
        if stop_state == "emergency" and not holds_lease(st, caller_id):
            return deny("GOVERNOR STOP (emergency, host free RAM critical). Return PARTIAL: result now.")
        if stop_state == "shrink" and not holds_lease(st, caller_id) and caller_id not in keep_set(st, cfg, s["stop_cap"]):
            return deny(f"GOVERNOR STOP (host memory {mb(host)}MB, workers over capacity {s['stop_cap']}). Return PARTIAL: result now.")
        return 0

    if rec and not rec["worker"]:
        # Principals are stopped only for HOST memory pressure: a busy CPU only slows them, and Docker VM
        # pressure is not relieved by stopping host agents. Newest first; one always keeps running.
        ids = [a for a, _ in principals(st, cfg)]
        mem_cap = max(1, int(host / cfg["agent_mb"])) if host is not None else len(ids)
        if host is not None and host < cfg["agent_mb"] and caller_id in ids[1:]:
            return deny("GOVERNOR STOP (emergency, host memory critical). Return PARTIAL: result now.")
        if host is not None and host < 1.5 * cfg["agent_mb"] and caller_id in ids[mem_cap:]:
            return deny(f"GOVERNOR STOP (host memory {host:.0f}MB, principals over capacity {mem_cap}). Return PARTIAL: result now.")

    if tool not in ("Agent", "Task"):
        return 0

    sub = (ev.get("tool_input") or {}).get("subagent_type", "")
    sub_team = team_of(sub)
    caller_team = team_of(caller)
    cap = s["cap"]

    if sub in TEAMS:  # principal spawn: allowed while within capacity, or when none runs
        running_p = len(principals(st, cfg)) + sum(1 for r in st["reserved"] if not r["worker"])
        if SEVERITY[state] >= SEVERITY["freeze"] and running_p >= max(1, cap):
            return deny(f"machine in {state}; {running_p} principals already running (capacity {cap}). Wait, or run it in this session.")
        st["reserved"].append({"team": sub, "t": now(), "worker": False})
        log(f"allow principal {sub}")
        return 0

    if is_worker(sub):
        if caller_team and caller_team != sub_team:
            return deny(f"{caller} may only spawn {caller_team}-worker, not {sub}.")
        if SEVERITY[state] >= SEVERITY["freeze"]:
            return deny(f"machine in {state} (CPU {s['cpu']:.0f}%, host free {mb(host)}MB). Do this task yourself sequentially or wait.")
        if s["docker"] is not None and s["docker"] < cfg["docker_freeze_mb"]:
            return deny(f"Docker VM free {s['docker']:.0f}MB < {cfg['docker_freeze_mb']}MB. Do this task yourself sequentially or wait.")
        # One shared pool, first come; a team with no worker yet always gets its floor of 1.
        used = len(workers(st, cfg)) + sum(1 for r in st["reserved"] if r["worker"])
        team_used = len(workers(st, cfg, sub_team)) + sum(1 for r in st["reserved"] if r["worker"] and r["team"] == sub_team)
        if used >= cap and team_used:
            return deny(f"worker capacity full ({used}/{cap}). Do this task yourself sequentially or wait.")
        st["reserved"].append({"team": sub_team, "t": now(), "worker": True})
        log(f"allow {sub} ({used + 1}/{cap}) cap={cap} cpu={s['cpu']:.0f}% host={mb(host)} eff={mb(s['eff'])} "
            f"docker={mb(s['docker'])} leases={len(st['leases'])} state={state}")
        return 0

    if caller_team:  # a principal trying to bypass with another agent type
        return deny(f"{caller} must use {caller_team}-worker for sub-agents, not '{sub}'.")
    return 0  # normal Claude Code usage outside the triad is untouched


def on_start(ev, st, cfg):
    aid, atype = ev.get("agent_id"), ev.get("agent_type")
    team = team_of(atype)
    if not aid or not team:
        return 0
    worker = is_worker(atype)
    for i, r in enumerate(st["reserved"]):
        if r["team"] == team and r["worker"] == worker:
            st["reserved"].pop(i)
            break
    st["running"][aid] = new_record(atype, now())
    log(f"start {atype} {aid}")
    return 0


def on_stop(ev, st, cfg):
    aid = ev.get("agent_id") or ""
    for label in [k for k, l in st["leases"].items() if l["holder"] == aid]:
        lease = st["leases"].pop(label)
        log(f"lease released on stop {label} holder {aid}")
        learn_from_lease(st, cfg, label, lease)
    for label in [k for k, h in st["pending_holder"].items() if h.get("aid") == aid]:
        st["pending_holder"].pop(label)
    for labs in st["needs"].values():
        for lab in [k for k, n in labs.items() if n.get("aid") == aid]:
            labs.pop(lab)
    rec = st["running"].pop(aid, None)
    if rec:
        log(f"stop {rec['type']} after {now() - rec['start']:.0f}s")
    return 0


# ---------- priority lanes ----------

def read_priority():
    try:
        with open(PRIORITY) as f:
            return [p for p in (line.strip() for line in f) if p]
    except OSError:
        return []


def priority_match(label, prefixes):
    return next((p for p in prefixes if label.startswith(p)), None)


def priority(args, st, cfg):
    sub, prefixes = (args[0] if args else ""), args[1:]
    if sub == "clear" and not prefixes:
        if os.path.exists(PRIORITY):
            os.remove(PRIORITY)
        st["priority_pending"] = {}
        log("priority clear")
        print("priority cleared")
        return 0
    if sub == "set" and prefixes and all(re.fullmatch(r"[A-Za-z0-9._/:-]{1,90}", p) for p in prefixes):
        tmp = PRIORITY + ".tmp"
        with open(tmp, "w") as f:
            f.write("\n".join(prefixes) + "\n")
        os.replace(tmp, PRIORITY)
        st["priority_pending"] = {k: v for k, v in st["priority_pending"].items() if priority_match(k, prefixes)}
        log("priority set " + " ".join(prefixes))
        print("priority " + " ".join(prefixes))
        return 0
    sys.stderr.write("usage: governor.py priority set <lease-name-prefix>... | priority clear\n")
    return 2


# ---------- local services ----------

def service_usage():
    """{service: MB} for every registered service running now (docker stats; ps RSS for dev servers), through the probe cache."""
    out = {}
    for name, used in docker_mem().items():
        svc = service_of_container(name)
        if svc:
            out[svc] = out.get(svc, 0.0) + used
    for svc, v in SERVICES.items():
        if "port" not in v:
            continue
        try:
            pids = probe(["lsof", "-nP", f"-iTCP:{v['port']}", "-sTCP:LISTEN", "-t"]).split()
            if pids:
                rss = probe(["ps", "-o", "rss=", "-p", ",".join(pids)])
                out[svc] = sum(int(x) for x in rss.split()) / 1024
        except Exception:
            pass
    return out


def docker_mem():
    """{container: MB} for every running container (docker stats through the probe cache)."""
    out = {}
    units = {"B": 1, "KiB": 1024, "kB": 1000, "MiB": 1024 ** 2, "MB": 1000 ** 2, "GiB": 1024 ** 3, "GB": 1000 ** 3}
    text = probe(["docker", "stats", "--no-stream", "--format", "{{.Name}}\t{{.MemUsage}}"], 15)
    for line in text.splitlines():
        name, _, usage = line.partition("\t")
        m = re.match(r"\s*([\d.]+)\s*([KMG]i?B|kB|B)", usage)
        if name and m:
            out[name] = out.get(name, 0.0) + float(m.group(1)) * units.get(m.group(2), 1) / (1024 * 1024)
    return out


def service_needs(st, cfg, svc):
    """Labels that declared a registered service, by its name or (dev servers) by port:<n>."""
    v = SERVICES.get(svc, {})
    return sorted(set(live_needs(st, cfg, svc)) | (set(live_needs(st, cfg, f"port:{v['port']}")) if "port" in v else set()))


def live_needs(st, cfg, svc):
    """Labels of live agents that declared svc (the session's own declarations live for heavy_ttl_s)."""
    alive = live(st, cfg)
    t = now()
    return sorted(lab for lab, n in st["needs"].get(svc, {}).items()
                  if n.get("aid") in alive or (n.get("aid") == "session" and t - n["t"] < cfg["heavy_ttl_s"]))


def idle_services(st, cfg, usage=None):
    """Running services whose stop command takes down nothing a live agent needs (its "stops" scope:
    a stop command that takes down a whole stack is offered only when no service in that stack is needed)."""
    def stoppable(svc):
        return not any(service_needs(st, cfg, o) for o in SERVICES[svc].get("stops", [svc]))
    usage = service_usage() if usage is None else usage
    return [(svc, used) for svc, used in sorted(usage.items(), key=lambda x: -x[1]) if stoppable(svc)]


AFTER_LOCK = []  # output that runs docker, lsof, ps or simctl, run by main() after state.lock is released


def defer_idle_hint(st, cfg):
    snap = copy.deepcopy(st)

    def show():
        hint = idle_hint(snap, cfg)
        if hint:
            print("  " + hint)
    AFTER_LOCK.append(show)


def idle_hint(st, cfg):
    idle = idle_services(st, cfg)
    if not idle:
        return ""
    return "idle services (no live agent needs them; stop with the repo's own command, note it on the bus): " + "; ".join(
        f"{svc} {used:.0f}MB ({SERVICES[svc]['repo']}: {SERVICES[svc]['stop']})" for svc, used in idle)


def service(args, st, cfg):
    sub = args[0] if args else ""
    if sub not in ("need", "release") or len(args) != 3 or not declarable(args[1]) \
            or not re.fullmatch(r"[A-Za-z0-9._/:-]{1,80}", args[2]):
        sys.stderr.write("usage: governor.py service need|release <service> <agent-label>\n"
                         f"services: {' '.join(SERVICES) or '(none configured: copy services.example.json to services.json)'}\n"
                         "also: simulator:<udid>|simulator:booted, port:<n>, container:<name>\n")
        return 2
    svc, label = args[1], args[2]
    pending = st["pending_holder"].pop(f"service:{svc}:{label}", None)
    if svc.startswith("simulator:"):  # simctl prints UDIDs in upper case
        svc = "simulator:booted" if svc.lower() == "simulator:booted" else svc.upper().replace("SIMULATOR:", "simulator:", 1)
    if sub == "release":
        st["needs"].get(svc, {}).pop(label, None)
        log(f"service release {svc} {label}")
        print(f"service released {svc} {label}")
        return 0
    aid = pending["aid"] if pending and pending.get("aid") in st["running"] else "session"
    st["needs"].setdefault(svc, {})[label] = {"aid": aid, "t": now()}
    log(f"service need {svc} {label} holder {aid}")
    v = SERVICES.get(svc)
    print(f"service need {svc} {label} (if stopped, start it: {v['repo']}: {v['start']})" if v else f"service need {svc} {label}")
    return 0


def heavy(args, st, cfg):
    sub = args[0] if args else ""
    label = args[1] if len(args) > 1 else ""
    if sub == "status":
        heavy_status(st, cfg)
        return 0
    pending = st["pending_holder"].pop(label, None) if sub in ("acquire", "release") else None
    if sub == "release":
        lease = st["leases"].pop(label, None)
        if lease is None:
            log(f"lease release {label} unknown")
            return 0
        log(f"lease release {label} holder {lease['holder']}")
        learn_from_lease(st, cfg, label, lease)
        return 0
    if sub != "acquire" or not LABEL_RE.fullmatch(label):
        sys.stderr.write("usage: governor.py heavy acquire|release <kind>:<name> | heavy status\n"
                         f"kinds: {' '.join(HEAVY_KINDS)}\n")
        return 2
    t = now()
    s = snapshot(st, cfg)
    prefixes = read_priority()
    prio = priority_match(label, prefixes)
    if s["host"] is not None and s["host"] < cfg["agent_mb"]:  # raw emergency: no renewal, no new heavy work
        if prio:
            st["priority_pending"][label] = t
        log(f"lease deny {label} reason=emergency host={mb(s['host'])} docker={mb(s['docker'])} state={s['state']}")
        print(f"heavy WAIT {label}: emergency, host free {mb(s['host'])}MB")
        defer_idle_hint(st, cfg)
        return 1
    if label in st["leases"]:
        st["leases"][label]["t"] = t
        log(f"lease renew {label}")
        print(f"heavy renewed {label}")
        return 0
    kind = label.split(":", 1)[0]
    held = len(st["leases"])
    reserve = heavy_reserve(st, cfg, learn_key(label))
    dock = s["docker"]
    reason = None
    # Priority lane: while a priority request was denied recently, other new leases wait (held ones are never revoked).
    waiting = next((p for p in prefixes if any(k.startswith(p) for k in st["priority_pending"])), None)
    if not prio and waiting:
        reason = f"GOVERNOR: priority work waiting ({waiting})"
    elif SEVERITY[s["state"]] >= SEVERITY["shrink"]:
        reason = f"state {s['state']}"
    elif dock is not None and dock < cfg["docker_shrink_mb"]:
        reason = f"docker free {dock:.0f}MB < {cfg['docker_shrink_mb']}MB"
    elif kind in DOCKER_KINDS and any(l["kind"] in DOCKER_KINDS for l in st["leases"].values()):
        reason = "another docker-kind lease held"
    elif kind in DOCKER_KINDS and dock is not None and dock < cfg["docker_freeze_mb"]:
        reason = f"docker free {dock:.0f}MB < {cfg['docker_freeze_mb']}MB"
    elif held and (s["eff"] is None or s["eff"] < reserve):
        reason = f"effective free {mb(s['eff'])}MB < reserve {reserve}MB with {held} held"
    if reason:
        if prio:
            st["priority_pending"][label] = t
        log(f"lease deny {label} reason={reason} host={mb(s['host'])} docker={mb(dock)} state={s['state']}")
        print(f"heavy WAIT {label}: {reason}")
        if not reason.startswith("GOVERNOR: priority") and "another docker-kind" not in reason:  # memory denials
            defer_idle_hint(st, cfg)
        return 1
    st["priority_pending"].pop(label, None)
    holder = pending["aid"] if pending and pending.get("aid") in st["running"] else "session"
    st["leases"][label] = {"kind": kind, "t": t, "t0": t, "holder": holder, "free_at": s["host"], "reserve": reserve}
    log(f"lease grant {label} holder {holder} held={held + 1} host={mb(s['host'])} docker={mb(dock)} state={s['state']} reserve={reserve}MB")
    print(f"heavy ok {label}")
    return 0


def heavy_status(st, cfg):
    t = now()
    _, host = read_vitals(st, cfg)
    for label, l in st["leases"].items():
        print(f"  lease {label} holder {l['holder']} age {t - l['t0']:.0f}s ttl_left {cfg['heavy_ttl_s'] - (t - l['t']):.0f}s "
              f"free_at {mb(l.get('free_at'))}MB reserve {lease_mb(l, cfg)}MB peak {mb(l.get('peak'))}MB")
    if st["leases"]:
        print(f"  leases reserve {reserved_mb(st, cfg, host):.0f}MB total (admission count)")
    else:
        print("  no heavy leases")


def status(st, cfg):
    s = snapshot(st, cfg)
    host = mb(s["host"]) + "MB" if s["host"] is not None else "unknown (install psutil)"
    print(f"CPU {s['cpu']:.0f}%  host free {host}  reserved {s['res']:.0f}MB  effective free {mb(s['eff'])}MB  "
          f"docker VM free {mb(s['docker'])}MB  capacity {s['cap']}  state {s['state']}  principals {len(principals(st, cfg))}")
    print("  workers " + "  ".join(f"{t} {len(workers(st, cfg, t))}" for t in TEAMS) + f"  (shared capacity {s['cap']})")
    heavy_status(st, cfg)
    prefixes = read_priority()
    print("  priority " + (" ".join(prefixes) if prefixes else "none")
          + "".join(f"  waiting {k} {now() - v:.0f}s" for k, v in st["priority_pending"].items()))
    la = st["learned"]
    print(f"  agent price {cfg['agent_mb']:.0f}MB (" + (f"learned, measured {la.get('agent_measured', 0)}MB per agent"
          if "agent_mb" in la else "config, not measured yet") + f"; bounds {cfg['agent_min_mb']}-{cfg['agent_max_mb']}MB)")
    print(f"  heavy reserve {cfg['heavy_mb']}MB until learned (floor {cfg['heavy_min_mb']}MB, margin {cfg['learn_margin_pct']}%)"
          + "".join(f"; {k} {heavy_reserve(st, cfg, k)}MB (peaks {' '.join(map(str, v['peaks']))})"
                    for k, v in sorted(la["heavy"].items())))
    for aid, r in st["running"].items():
        tag = " stale" if is_stale(st, cfg, aid, r) else ""
        print(f"  - {r['type']} {aid} {now() - r['start']:.0f}s, last seen {now() - r['last_seen']:.0f}s ago{tag}")
    snap = copy.deepcopy(st)
    AFTER_LOCK.append(lambda: team_view(snap, cfg, service_status(snap, cfg)))
    return 0


def service_status(st, cfg):
    usage = service_usage()
    idle = {svc for svc, _ in idle_services(st, cfg, usage)}
    for svc in SERVICES:
        who = service_needs(st, cfg, svc)
        if svc in usage or who:
            state_txt = (f"running {usage[svc]:.0f}MB" if svc in usage else "stopped") + \
                (f", needed by {' '.join(who)}" if who else ((", idle" if svc in idle else ", idle but its stop also stops a needed service") if svc in usage else ""))
            print(f"  service {svc}: {state_txt}  ({SERVICES[svc]['repo']}: stop {SERVICES[svc]['stop']}; start {SERVICES[svc]['start']})")
    return usage


# ---------- team view (read-only: it never stops or changes anything) ----------

def probe(argv, timeout=5):
    """Stdout of a read-only command ("" on failure), reused for PROBE_CACHE_S by every governor process (probes.json)."""
    key, t, cache = "\0".join(argv), now(), {}
    try:
        with open(PROBES) as f:
            cache = json.load(f)
        hit = cache[key]
        if 0 <= t - hit["t"] < PROBE_CACHE_S and isinstance(hit["out"], str):
            return hit["out"]
    except Exception:
        pass
    try:
        import subprocess
        out = subprocess.run(argv, capture_output=True, text=True, timeout=timeout).stdout
    except Exception:
        out = ""
    t = now()  # a slow command's answer is fresh from when it returns
    tmp = f"{PROBES}.{os.getpid()}.tmp"
    try:
        keep = {k: v for k, v in cache.items() if isinstance(v, dict) and good_num(v.get("t")) and 0 <= t - v["t"] < PROBE_CACHE_S} \
            if isinstance(cache, dict) else {}
        keep[key] = {"t": t, "out": out}
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:  # ps lines: owner only
            json.dump(keep, f)
        os.replace(tmp, PROBES)
    except Exception:
        try:
            os.remove(tmp)
        except OSError:
            pass
    return out


def etime_s(text):
    """ps etime ([[dd-]hh:]mm:ss) in seconds; None if unreadable."""
    try:
        days, _, rest = text.strip().rpartition("-")
        parts = [int(x) for x in rest.split(":")]
        if len(parts) > 3:
            return None
        while len(parts) < 3:
            parts.insert(0, 0)
        return int(days or 0) * 86400 + parts[0] * 3600 + parts[1] * 60 + parts[2]
    except ValueError:
        return None


def age(sec):
    if sec is None:
        return "age n/a"
    sec = int(sec)
    if sec >= 86400:
        return f"up {sec // 86400}d{sec % 86400 // 3600}h"
    return f"up {sec // 3600}h{sec % 3600 // 60:02d}m" if sec >= 3600 else f"up {sec // 60}m"


def processes():
    """{pid: (ppid, rss MB, age s, command line)} for every process."""
    out = {}
    for line in probe(["ps", "-axo", "pid=,ppid=,rss=,etime=,command="]).splitlines():
        parts = line.split(None, 4)
        if len(parts) == 5 and parts[0].isdigit() and parts[1].isdigit() and parts[2].isdigit():
            out[int(parts[0])] = (int(parts[1]), int(parts[2]) / 1024, etime_s(parts[3]), parts[4])
    return out


def tree_mb(procs, root):
    kids = {}
    for pid, p in procs.items():
        kids.setdefault(p[0], []).append(pid)
    total, todo, seen = 0.0, [root], set()
    while todo:
        pid = todo.pop()
        if pid in seen or pid not in procs:
            continue
        seen.add(pid)
        total += procs[pid][1]
        todo += kids.get(pid, [])
    return total


def listening_ports():
    """{port: (pid, command)} for TCP listeners whose command is a dev process (DEV_CMD_RE)."""
    out, pid, cmd = {}, None, ""
    for line in probe(["lsof", "-nP", "-iTCP", "-sTCP:LISTEN", "+c", "0", "-Fpcn"]).splitlines():
        tag, val = line[:1], line[1:]
        if tag == "p":
            pid, cmd = (int(val) if val.isdigit() else None), ""
        elif tag == "c":
            cmd = val
        elif tag == "n" and pid is not None and DEV_CMD_RE.fullmatch(cmd):
            port = val.rpartition(":")[2]
            if port.isdigit():
                out.setdefault(int(port), (pid, cmd))
    return out


def cwds(pids):
    """{pid: cwd} through one lsof call."""
    out, pid = {}, None
    if not pids:
        return out
    for line in probe(["lsof", "-a", "-p", ",".join(map(str, sorted(pids))), "-d", "cwd", "-Fn"]).splitlines():
        if line[:1] == "p":
            pid = int(line[1:]) if line[1:].isdigit() else None
        elif line[:1] == "n" and pid is not None:
            out[pid] = line[1:]
    return out


def booted_simulators():
    """[(udid, name, runtime)] from simctl's JSON list of booted devices."""
    try:
        devices = json.loads(probe(["xcrun", "simctl", "list", "devices", "booted", "-j"], 10) or "{}").get("devices", {})
        return [(d["udid"], d.get("name", "?"), rt.rpartition(".")[2]) for rt, ds in devices.items() for d in ds
                if isinstance(d, dict) and d.get("state") == "Booted" and isinstance(d.get("udid"), str)]
    except (ValueError, AttributeError, TypeError):
        return []


def workspace_root():
    """Nearest directory from the cwd upward that holds .triad/ (None outside a triad project)."""
    d = os.getcwd()
    while True:
        if os.path.isdir(os.path.join(d, ".triad")):
            return d
        if os.path.dirname(d) == d:
            return None
        d = os.path.dirname(d)


def where(path, root):
    path, root = os.path.realpath(path), root and os.path.realpath(root)
    if root and (path + "/").startswith(root.rstrip("/") + "/") and path != root:
        parts = os.path.relpath(path, root).split(os.sep)
        return "repo " + "/".join(parts[:2] if parts[0].startswith(".") else parts[:1])  # .worktrees/<name>
    home = os.path.expanduser("~")
    return "cwd " + ("~" + path[len(home):] if path.startswith(home + "/") else path)


def declared(st, cfg, *names):
    who = sorted({lab for n in names for lab in live_needs(st, cfg, n)})
    return "declared by " + " ".join(who) if who else "undeclared"


def team_resources(st, cfg, usage=None):
    """One line per running local resource the team could be using, each with its declarations."""
    lines, procs = [], processes()
    ups = dict(line.split("\t", 1) for line in probe(["docker", "ps", "--format", "{{.Names}}\t{{.Status}}"]).splitlines() if "\t" in line)
    listen = listening_ports()
    for svc, used in sorted((service_usage() if usage is None else usage).items()):
        v = SERVICES.get(svc, {})
        up = next((u for name, u in sorted(ups.items()) if service_of_container(name) == svc), None)
        if "port" in v and v["port"] in listen and listen[v["port"]][0] in procs:
            up = age(procs[listen[v["port"]][0]][2])
        who = service_needs(st, cfg, svc)
        lines.append(f"service {svc}: {used:.0f}MB, {up or 'age n/a'}, " + ("declared by " + " ".join(who) if who else "undeclared"))
    sims = booted_simulators()
    for udid, name, rt in sims:
        root = next((pid for pid, p in procs.items() if "launchd_sim" in p[3] and udid in p[3]), None)
        mem = f"{tree_mb(procs, root):.0f}MB, {age(procs[root][2])}" if root else "memory n/a"
        lines.append(f"simulator {name} ({rt}, {udid}): booted, {mem}, {declared(st, cfg, 'simulator:' + udid, 'simulator:booted')}")
    sim_needs = [k for k in st["needs"] if k.startswith("simulator:")]
    for pid, p in sorted(procs.items()):
        if p[3].split(" -")[0].endswith("/Simulator.app/Contents/MacOS/Simulator"):
            lines.append(f"app Simulator (pid {pid}): {p[1]:.0f}MB, {age(p[2])}, {declared(st, cfg, *sim_needs)}")
    taken = {v["port"] for v in SERVICES.values() if "port" in v}
    ports = {port: pc for port, pc in listen.items() if port not in taken}
    dirs, root = cwds({pid for pid, _ in ports.values()}), workspace_root()
    for port, (pid, cmd) in sorted(ports.items()):
        p = procs.get(pid)
        started = time.strftime("%H:%M", time.localtime(now() - p[2])) if p and p[2] is not None else "?"
        mem = f"{tree_mb(procs, pid):.0f}MB, {age(p[2])} since {started}" if p else "memory n/a"
        loc = (", " + where(dirs[pid], root)) if pid in dirs else ""
        lines.append(f"port :{port} {cmd} (pid {pid}{loc}): {mem}, {declared(st, cfg, 'port:' + str(port))}")
    mem = docker_mem()
    for name, up in sorted(ups.items()):
        if name and not service_of_container(name):
            used = f"{mem[name]:.0f}MB" if name in mem else "memory n/a"
            lines.append(f"container {name}: {used}, {up or 'status n/a'}, {declared(st, cfg, 'container:' + name)}")
    return lines


def team_board():
    """[(agent, step, eta)] from the nearest .triad/team-board.md from the cwd upward (empty when there is none)."""
    d = os.getcwd()
    while not os.path.isfile(os.path.join(d, ".triad", "team-board.md")):
        if os.path.dirname(d) == d:
            return []
        d = os.path.dirname(d)
    try:
        with open(os.path.join(d, ".triad", "team-board.md"), encoding="utf-8") as f:
            rows = [[c.strip() for c in line.strip().strip("|").split("|")] for line in f if line.lstrip().startswith("|")]
    except (OSError, ValueError):
        return []
    sep = lambda r: any(r) and all(re.fullmatch(r":?-+:?", c) for c in r if c)
    head = [h.lower() for h in rows[0]] if len(rows) > 1 and sep(rows[1]) else []  # a header is the row above |---|
    eta = next((i for i, h in enumerate(head) if h.startswith("eta")), None)
    cut = lambda text, n: text if len(text) <= n else text[:n - 3] + "..."
    return [(cut(r[0], 30), cut(r[1] if len(r) > 1 else "", 90), cut(r[eta] if eta is not None and eta < len(r) else "", 40))
            for r in rows[1 if head else 0:] if r and not sep(r)]


def team_view(st, cfg, usage=None):
    t = now()
    print("team (who works on what; read-only, probes cached 10 s)")
    owned, leases = {}, {}
    for svc, labs in st["needs"].items():
        for lab, n in labs.items():
            if n.get("aid") != "session" or t - n["t"] < cfg["heavy_ttl_s"]:
                owned.setdefault(n.get("aid"), []).append(f"{svc} ({lab})")
    for label, l in st["leases"].items():
        leases.setdefault(l["holder"], []).append(label)
    rows = [(aid, f"{r['type']} {aid}, started {time.strftime('%H:%M', time.localtime(r['start']))}, "
                  f"last seen {t - r['last_seen']:.0f}s ago" + (" stale" if is_stale(st, cfg, aid, r) else ""))
            for aid, r in sorted(st["running"].items(), key=lambda x: x[1]["start"])]
    if "session" in owned or "session" in leases:
        rows.append(("session", "session (main conversation)"))
    for aid, text in rows:
        print(f"  agent {text}: services {', '.join(sorted(owned.get(aid, []))) or 'none'}; "
              f"leases {', '.join(sorted(leases.get(aid, []))) or 'none'}")
    if not rows:
        print("  no agents registered")
    for line in team_resources(st, cfg, usage):
        print("  resource " + line)
    board = team_board()
    if board:
        print("  board (.triad/team-board.md): agent | step | ETA")
        for agent, step, eta in board:
            print(f"    {agent} | {step} | {eta}")


def team(st, cfg):
    snap = copy.deepcopy(st)
    AFTER_LOCK.append(lambda: team_view(snap, cfg))
    return 0


def main(argv, stdin):
    cmd = argv[0] if argv else "status"
    cfg = load_config()
    AFTER_LOCK.clear()
    ev = {}
    if cmd in ("pre", "start", "stop"):
        try:
            ev = json.loads(stdin.read())
        except ValueError:
            return 0
        if not isinstance(ev, dict):
            return 0
    elif cmd == "heavy" and len(argv) < 2:
        sys.stderr.write("usage: governor.py heavy acquire|release <kind>:<name> | heavy status\n")
        return 2
    with open(LOCK, "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            with open(STATE) as f:
                st = json.load(f)
        except (OSError, ValueError):
            st = {}
        if cmd == "reset":  # clears counts, keeps what was learned
            st = {"learned": st.get("learned")} if isinstance(st, dict) else {}
        try:
            if not isinstance(st, dict):
                raise TypeError(f"state is {type(st).__name__}")
            normalize(st)
            cleanup(st, cfg)
            learn_agent_price(st, cfg)
        except (AttributeError, TypeError, KeyError, ValueError) as e:  # wrong-shaped state: reset once
            log(f"ERROR state.json wrong shape ({e!r}), reset")
            st = {}
            normalize(st)
        if cmd in ("status", "reset"):
            code = status(st, cfg)
        elif cmd == "heavy":
            code = heavy(argv[1:], st, cfg)
        elif cmd == "priority":
            code = priority(argv[1:], st, cfg)
        elif cmd == "service":
            code = service(argv[1:], st, cfg)
        elif cmd == "team":
            code = team(st, cfg)
        else:
            code = {"pre": on_pre, "start": on_start, "stop": on_stop}[cmd](ev, st, cfg)
        tmp = STATE + ".tmp"
        with open(tmp, "w") as f:
            json.dump(st, f)
        os.replace(tmp, STATE)
    for show in AFTER_LOCK:  # the docker, lsof, ps and simctl probes run here, outside state.lock
        show()
    return code or 0


def run(argv, stdin):
    try:
        return main(argv, stdin)
    except Exception as e:  # fail open
        try:
            log(f"ERROR {e!r}")
        except OSError:
            pass
        return 0


if __name__ == "__main__":
    sys.exit(run(sys.argv[1:], sys.stdin))
