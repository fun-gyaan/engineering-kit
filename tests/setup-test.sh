#!/usr/bin/env bash
# Self-check for setup.sh: runs it twice into temp HOMEs (never the real one). Exit 0 only if every case passes.
set -euo pipefail
KIT="$(cd "$(dirname "$0")/.." && pwd)"
# Every temp home and the self-checks' temp dirs live under one private TMPDIR, removed on exit.
ROOT="$(mktemp -d "${TMPDIR:-/tmp}/setup-test.XXXXXX")"
trap 'rm -rf "${ROOT:?}"' EXIT
export TMPDIR="$ROOT"
fail() { echo "FAIL $*" >&2; exit 1; }
home() { mktemp -d "$ROOT/home.XXXXXX"; }
mode() { python3 -c 'import os, sys; print(oct(os.stat(sys.argv[1]).st_mode & 0o777)[2:])' "$1"; }  # same on macOS and Linux
run() { HOME="$1" bash "$KIT/setup.sh" >/dev/null; }

# 0 the scripts users run directly keep their executable bit.
for f in setup.sh governor/governor.py tests/setup-test.sh; do [ -x "$KIT/$f" ] || fail "0 $f is not executable"; done
echo "ok  0 setup.sh, governor.py and this test are executable"

# 1 CLAUDE.md without a trailing newline: the import goes on its own line, once.
H="$(home)"; mkdir -p "$H/.claude"; printf 'my rules' > "$H/.claude/CLAUDE.md"
run "$H"; run "$H"
[ "$(cat "$H/.claude/CLAUDE.md")" = "$(printf 'my rules\n@~/.claude/AGENTS.md')" ] || fail "1 CLAUDE.md: $(cat "$H/.claude/CLAUDE.md")"
echo "ok  1 CLAUDE.md without trailing newline gets the import on its own line, once"

# 2 equivalent hook commands (absolute path, \$HOME) count as the kit's hooks; other hooks and keys are kept.
H="$(home)"; mkdir -p "$H/.claude"
cat > "$H/.claude/settings.json" <<EOF
{"theme": "dark", "hooks": {
 "PreToolUse": [{"matcher": "*", "hooks": [{"type": "command", "command": "/usr/bin/python3 $H/.claude/governor/governor.py pre"}]}],
 "SubagentStart": [{"hooks": [{"type": "command", "command": "python3 \"\$HOME/.claude/governor/governor.py\" start"}]}],
 "Stop": [{"hooks": [{"type": "command", "command": "python3 $H/.claude/hooks/delivery-check.py"}, {"type": "command", "command": "echo mine"}]}]}}
EOF
run "$H"; run "$H"
python3 - "$H/.claude/settings.json" <<'PY' || fail "2 hooks"
import json, sys
cfg = json.load(open(sys.argv[1]))
cmds = {e: [h["command"] for g in gs for h in g["hooks"]] for e, gs in cfg["hooks"].items()}
assert cfg["theme"] == "dark"
assert len(cmds["PreToolUse"]) == 1, cmds
assert len(cmds["SubagentStart"]) == 2 and sum("governor.py" in c for c in cmds["SubagentStart"]) == 1, cmds
assert len(cmds["Stop"]) == 2 and "echo mine" in cmds["Stop"], cmds
assert len(cmds["SubagentStop"]) == 2 and len(cmds["UserPromptSubmit"]) == 1, cmds
post = [(g.get("matcher"), h["command"]) for g in cfg["hooks"]["PostToolUse"] for h in g["hooks"]]
assert len(post) == 1 and post[0][0] == "Edit|Write|Bash" and "bus-stamp.py" in post[0][1], post
PY
for f in agents/integrator.md governor/README.md hooks/bus-stamp.py; do [ -f "$H/.claude/$f" ] || fail "2 installed $f"; done
echo "ok  2 equivalent hook commands are not registered twice; other hooks and keys kept"

# 2b a bus-stamp entry the user narrowed to another matcher is kept and not registered twice.
H="$(home)"; mkdir -p "$H/.claude"
echo '{"hooks": {"PostToolUse": [{"matcher": "Edit|Write", "hooks": [{"type": "command", "command": "python3 ~/.claude/hooks/bus-stamp.py"}]}]}}' > "$H/.claude/settings.json"
run "$H"
python3 - "$H/.claude/settings.json" <<'PY' || fail "2b bus-stamp matcher"
import json, sys
post = [(g.get("matcher"), h["command"]) for g in json.load(open(sys.argv[1]))["hooks"]["PostToolUse"] for h in g["hooks"]]
assert post == [("Edit|Write", "python3 ~/.claude/hooks/bus-stamp.py")], post
PY
echo "ok  2b a narrowed bus-stamp entry is kept, not doubled"

# 3 a symlinked settings.json stays a symlink, its target is updated and keeps its mode.
H="$(home)"; mkdir -p "$H/.claude" "$H/dotfiles"
echo '{}' > "$H/dotfiles/settings.json"; chmod 600 "$H/dotfiles/settings.json"
ln -s "$H/dotfiles/settings.json" "$H/.claude/settings.json"
run "$H"
[ -L "$H/.claude/settings.json" ] || fail "3 symlink replaced"
grep -q 'governor.py pre' "$H/dotfiles/settings.json" || fail "3 target not updated"
[ "$(mode "$H/dotfiles/settings.json")" = 600 ] || fail "3 mode changed"
echo "ok  3 symlinked settings.json stays a symlink; target updated with its mode kept"

# 4 a governor entry under a narrower matcher (Bash) does not stand in for the kit's "*" hook; the verb is anchored.
H="$(home)"; mkdir -p "$H/.claude"
cat > "$H/.claude/settings.json" <<'JSON'
{"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "python3 /opt/mygov/governor/governor.py pre"}]}],
 "SubagentStart": [{"hooks": [{"type": "command", "command": "python3 ~/.claude/governor/governor.py start --verbose"}]}]}}
JSON
run "$H"; run "$H"
python3 - "$H/.claude/settings.json" <<'PY' || fail "4 matcher"
import json, sys
cfg = json.load(open(sys.argv[1]))
pre = [(g.get("matcher"), h["command"]) for g in cfg["hooks"]["PreToolUse"] for h in g["hooks"]]
assert pre == [("Bash", "python3 /opt/mygov/governor/governor.py pre"), ("*", "python3 ~/.claude/governor/governor.py pre")], pre
start = [h["command"] for g in cfg["hooks"]["SubagentStart"] for h in g["hooks"]]
assert "python3 ~/.claude/governor/governor.py start" in start and len(start) == 3, start
PY
echo "ok  4 a Bash-matcher governor entry does not suppress the kit's * hook; the verb is anchored"

echo "setup-test: 6/6 passed"
