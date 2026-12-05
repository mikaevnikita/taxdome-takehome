---
name: workflow-release
description: Phase release - final README, deliverables from PROJECT.md, AI log export and final commits, with the owner's approval.
disable-model-invocation: true
---

Precondition: `.claude/phase` is `release` and the latest review iteration passed or the owner
accepted the remaining findings. Otherwise stop.

1. Check the deliverables listed in `PROJECT.md` one by one; report what is missing.
2. Write or update `README.md` as `PROJECT.md` requires. By default: what it is, the approach,
   key decisions and trade-offs (link ADRs), assumptions, known limitations and accepted
   findings, possible improvements, how to run, test and verify (commands from `PROJECT.md`).
3. Verify from a clean clone in a temporary directory: install, start, run the full gate, send
   the example request. Show the output.
4. AI logs, only if `PROJECT.md` asks for them: copy the session transcripts unchanged
   (`~/.claude/projects/<project>/*.jsonl` and their `subagents/` folders) into `ai-logs/`; the
   owner may add `/export` text versions. Never edit them.
5. Propose final commits; commit and push only with the owner's approval.

## Owner review (Plannotator)

Open `README.md` with the `plannotator` tool with `{"action": "annotate", "target": "README.md", "gate": true}` (no tool: `plannotator annotate README.md --gate --json`), then the final changes with the `plannotator` tool with `{"action": "review", "gate": true}` (no tool: `plannotator review --gate`).

The call returns at once; end your turn and wait for the decision. Approved → continue with the gate step. Annotated → address every annotation, then open the review again. Never treat a closed or dismissed session as approval.
