#!/usr/bin/env python3
"""PreToolUse guard: limits which project files may be written in the current workflow phase.

The phase is the single word in .claude/phase (see CLAUDE.md, section 4). Writes outside the
project directory (scratchpad, memory) are not restricted. Blocking = exit code 2 + reason on stderr.
"""
import fnmatch
import json
import os
import sys

# Paths each phase may write, as glob patterns relative to the project root.
DOCS_EDIT = ["docs/*", "CLAUDE.md", "PROJECT.md", "README.md", ".claude/agents/*",
             ".claude/hooks/*", ".claude/skills/*", ".claude/settings.json", ".gitignore",
             "rules/*"]
BUILD = ["src/*", "migrations/*", "pyproject.toml", "uv.lock", "Dockerfile", "docker-compose.yml",
         ".dockerignore", "Makefile", "scripts/*"]
ALLOWED = {
    "prd": DOCS_EDIT,
    "todo": DOCS_EDIT,
    "arch": DOCS_EDIT + ["api/*"],
    "scaffold": BUILD + ["README.md", "docs/*", ".gitignore"],
    "tests": ["tests/*", "docs/traceability.md"],
    "implement": BUILD,
    "acceptance": ["autotests/*", "docs/autotests/*", "docs/PRD.md"],
    "perf": ["loadtests/*", "docs/loadtests/*", "docs/PRD.md"],
    "review": ["docs/reviews/*"],
    "release": ["README.md", "ai-logs/*", "docs/*", "CLAUDE.md", "PROJECT.md"],
}
# Writable in every phase (the main agent keeps the todo list current).
ALWAYS_ALLOWED = ["docs/todo.md"]
# Never writable by Edit/Write; changed by the main agent through the shell with the owner's OK.
ALWAYS_BLOCKED = [".claude/phase", ".claude/protected-interfaces.txt",
                  ".claude/readonly-files.txt", "vendor/*"]
# Contract files: only the arch phase may change them.
CONTRACT = ["api/*"]


def read_patterns(root, name):
    try:
        with open(os.path.join(root, name), encoding="utf-8") as f:
            lines = (line.split("#", 1)[0].strip() for line in f)
            return [line for line in lines if line]
    except FileNotFoundError:
        return []


def matches(path, patterns):
    return any(fnmatch.fnmatch(path, p) for p in patterns)


def block(reason):
    print(f"Blocked by workflow guard: {reason}", file=sys.stderr)
    sys.exit(2)


def main():
    event = json.load(sys.stdin)
    tool_input = event.get("tool_input") or {}
    target = tool_input.get("file_path") or tool_input.get("notebook_path")
    if not target:
        return

    root = os.path.realpath(os.environ.get("CLAUDE_PROJECT_DIR") or event.get("cwd") or ".")
    path = os.path.realpath(os.path.join(root, target))
    if os.path.commonpath([root, path]) != root:
        return  # outside the project: not governed by the workflow
    rel = os.path.relpath(path, root)

    try:
        with open(os.path.join(root, ".claude/phase"), encoding="utf-8") as f:
            phase = f.read().strip()
    except FileNotFoundError:
        block(".claude/phase is missing; ask the owner which phase we are in.")

    if phase not in ALLOWED:
        block(f"unknown phase '{phase}' in .claude/phase.")
    if matches(rel, ALWAYS_ALLOWED):
        return
    if matches(rel, ALWAYS_BLOCKED + read_patterns(root, ".claude/readonly-files.txt")):
        block(f"{rel} is never edited by tools; the main agent changes it via the shell "
              "with the owner's approval.")
    if matches(rel, CONTRACT) and phase != "arch":
        block(f"{rel} is the API contract; it changes only in the arch phase.")
    if phase == "implement" and matches(rel, read_patterns(root, ".claude/protected-interfaces.txt")):
        block(f"{rel} is a protected interface; the implementer may not change it. "
              "Interface changes require going back to the arch phase with the owner.")
    if not matches(rel, ALLOWED[phase]):
        block(f"phase '{phase}' may write only {ALLOWED[phase]}, not {rel}.")


if __name__ == "__main__":
    main()
