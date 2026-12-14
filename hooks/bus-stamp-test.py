#!/usr/bin/env python3
"""Self-check for bus-stamp.py: python3 ~/.claude/hooks/bus-stamp-test.py (exit 0 = pass)."""
import importlib.util
import json
import os
import tempfile

spec = importlib.util.spec_from_file_location("bs", os.path.join(os.path.dirname(os.path.abspath(__file__)), "bus-stamp.py"))
bs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bs)

d = tempfile.mkdtemp()
os.makedirs(os.path.join(d, ".triad"))
bus = os.path.join(d, ".triad", "bus.jsonl")
L = lambda **k: json.dumps(k)
read = lambda: [json.loads(x) if x.startswith("{") else x for x in open(bus).read().splitlines()]

# history without ts: only the newest line is stamped
open(bus, "w").write(L(n=1) + "\n" + L(n=2) + "\n")
assert bs.stamp(bus, "T1") and [("ts" in e) for e in read()] == [False, True]
# every line after the last stamped one gets a stamp; stamped lines keep theirs; non-JSON is left alone
open(bus, "a").write(L(n=3) + "\nnot json\n" + L(n=4) + "\n")
assert bs.stamp(bus, "T2")
r = read()
assert r[1]["ts"] == "T1" and r[2]["ts"] == "T2" and r[3] == "not json" and r[4]["ts"] == "T2", r
assert list(r[2])[0] == "ts"
# nothing new: no rewrite
assert bs.stamp(bus, "T3") is False
# hook input routing
assert bs.find_bus({"tool_name": "Edit", "tool_input": {"file_path": bus}}) == bus
assert bs.find_bus({"tool_name": "Bash", "cwd": d, "tool_input": {"command": "echo x >> .triad/bus.jsonl"}}) == os.path.realpath(bus)
assert bs.find_bus({"tool_name": "Bash", "cwd": d, "tool_input": {"command": "ls"}}) is None
assert bs.find_bus({"tool_name": "Write", "tool_input": {"file_path": os.path.join(d, "x.md")}}) is None
print("bus-stamp selfcheck: pass")
