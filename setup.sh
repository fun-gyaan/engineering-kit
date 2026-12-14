#!/usr/bin/env bash
# One-time setup per machine: installs the agent rules, agents, triad skill, Resource Governor, hooks and
# review entry points under $HOME, and registers the hooks in ~/.claude/settings.json.
# Safe to run again: a changed file is kept as <file>.bak before it is replaced; config.json and
# services.json are never overwritten; hook entries are added only when missing.
set -euo pipefail

KIT="$(cd "$(dirname "$0")" && pwd)"
CLAUDE="$HOME/.claude"

command -v python3 >/dev/null || { echo "setup: python3 is required" >&2; exit 1; }

put() {  # put <source> <destination>: copy, keeping a differing existing file as .bak
  local src="$1" dst="$2"
  mkdir -p "$(dirname "$dst")"
  if [ -f "$dst" ] && ! cmp -s "$src" "$dst"; then
    cp -p "$dst" "$dst.bak"
    echo "  kept previous $dst as $dst.bak"
  fi
  cp "$src" "$dst"
}

put_once() {  # put_once <source> <destination>: copy only when the destination is missing
  mkdir -p "$(dirname "$2")"
  [ -e "$2" ] || cp "$1" "$2"
}

echo "Installing into $CLAUDE"
put "$KIT/AGENTS.md" "$CLAUDE/AGENTS.md"
for f in "$KIT"/agents/*.md; do put "$f" "$CLAUDE/agents/$(basename "$f")"; done
put "$KIT/skills/triad/SKILL.md" "$CLAUDE/skills/triad/SKILL.md"
for f in governor.py selfcheck.py services.example.json README.md; do put "$KIT/governor/$f" "$CLAUDE/governor/$f"; done
put_once "$KIT/governor/config.json" "$CLAUDE/governor/config.json"
[ -e "$CLAUDE/governor/services.json" ] || echo '{}' > "$CLAUDE/governor/services.json"
for f in delivery-check.py delivery-check-test.py bus-stamp.py bus-stamp-test.py; do put "$KIT/hooks/$f" "$CLAUDE/hooks/$f"; done
put "$KIT/.claude/commands/review.md" "$CLAUDE/commands/review.md"
put "$KIT/codex/prompts/review.md" "$HOME/.codex/prompts/review.md"

# Claude Code reads ~/.claude/CLAUDE.md; it pulls in AGENTS.md by reference.
touch "$CLAUDE/CLAUDE.md"
if ! grep -qxF '@~/.claude/AGENTS.md' "$CLAUDE/CLAUDE.md"; then
  [ -s "$CLAUDE/CLAUDE.md" ] && [ -n "$(tail -c 1 "$CLAUDE/CLAUDE.md")" ] && printf '\n' >> "$CLAUDE/CLAUDE.md"
  printf '@~/.claude/AGENTS.md\n' >> "$CLAUDE/CLAUDE.md"
fi

python3 - "$CLAUDE/settings.json" <<'PY'
import json, os, re, sys, tempfile
# Write through a symlinked settings.json to its target and keep the file's mode.
path = os.path.realpath(sys.argv[1])
try:
    with open(path) as f:
        cfg = json.load(f)
    mode = os.stat(path).st_mode & 0o7777
except FileNotFoundError:
    cfg, mode = {}, 0o644
gov = "python3 ~/.claude/governor/governor.py"
dc = 'python3 "$HOME/.claude/hooks/delivery-check.py"'
# Each kit hook is recognised by its script and verb, whatever form the path takes (~, $HOME or absolute),
# and only in a group that applies to every tool (matcher "*", empty or absent): an entry under a narrower
# matcher such as "Bash" does not stand in for the kit's hook.
GOV = r"governor/governor\.py[\"']?\s+%s\s*$"
DC = r"hooks/delivery-check\.py[\"']?\s*$"
bs = 'python3 "$HOME/.claude/hooks/bus-stamp.py"'
BS = r"hooks/bus-stamp\.py[\"']?\s*$"
BS_MATCH = "Edit|Write|Bash"
wanted = [("PreToolUse", "*", f"{gov} pre", GOV % "pre"),
          ("SubagentStart", None, f"{gov} start", GOV % "start"),
          ("SubagentStart", None, dc, DC),
          ("SubagentStop", None, f"{gov} stop", GOV % "stop"),
          ("SubagentStop", None, dc, DC),
          ("UserPromptSubmit", None, dc, DC),
          ("Stop", None, dc, DC),
          ("PostToolUse", BS_MATCH, bs, BS)]
hooks = cfg.setdefault("hooks", {})
for event, matcher, command, pattern in wanted:
    groups = hooks.setdefault(event, [])
    # bus-stamp counts under any matcher: a user who narrowed it (e.g. "Edit|Write") keeps their entry.
    if any(re.search(pattern, h.get("command", "")) for g in groups
           if g.get("matcher") in (None, "", "*", matcher) or command == bs
           for h in g.get("hooks", [])):
        continue
    entry = {"type": "command", "command": command}
    if command in (dc, bs):
        entry["timeout"] = 10
    groups.append({"matcher": matcher, "hooks": [entry]} if matcher else {"hooks": [entry]})
fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".settings.")
try:
    with os.fdopen(fd, "w") as f:
        json.dump(cfg, f, indent=2)
        f.write("\n")
    os.chmod(tmp, mode)
    os.replace(tmp, path)
finally:
    if os.path.exists(tmp):
        os.remove(tmp)  # only on failure: after os.replace the temp name is gone
PY

echo "Checking the installed Governor, delivery-check and bus-stamp hooks"
python3 "$CLAUDE/governor/selfcheck.py" "$CLAUDE/governor/governor.py" | tail -1
python3 "$CLAUDE/hooks/delivery-check-test.py" "$CLAUDE/hooks/delivery-check.py" | tail -1
python3 "$CLAUDE/hooks/bus-stamp-test.py"
python3 -c 'import psutil' 2>/dev/null || echo "note: install psutil (python3 -m pip install psutil) so the Governor can read free memory"
echo "Done. List your local services in $CLAUDE/governor/services.json (format: services.example.json)."
