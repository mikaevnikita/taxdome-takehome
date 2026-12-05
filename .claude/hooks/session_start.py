#!/usr/bin/env python3
"""SessionStart hook: prints the workflow phase and todo progress into the session context."""
import os
import re

root = os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()


def read(name):
    try:
        with open(os.path.join(root, name), encoding="utf-8") as f:
            return f.read()
    except FileNotFoundError:
        return None


phase = (read(".claude/phase") or "missing").strip()
print(f"Workflow phase: {phase} (see CLAUDE.md section 4; /workflow-status for details).")

todo = read("docs/todo.md")
if todo is None:
    print("Todo list: docs/todo.md does not exist yet.")
else:
    rows = [r for r in todo.splitlines() if r.startswith("|") and not re.match(r"^\|\s*(ID|-)", r)]
    counts = {}
    current = []
    for row in rows:
        cells = [c.strip() for c in row.strip("|").split("|")]
        if len(cells) < 4:
            continue
        status = cells[3].strip("` ").lower()
        counts[status] = counts.get(status, 0) + 1
        if status == "in-progress":
            current.append(cells[0])
    summary = ", ".join(f"{k}: {v}" for k, v in sorted(counts.items())) or "no items"
    print(f"Todo list: {summary}.")
    if current:
        print(f"In progress (batch): {', '.join(current)}.")
