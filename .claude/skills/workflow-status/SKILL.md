---
name: workflow-status
description: Show where the project is in the workflow - current phase, todo progress, open gates and the next command to run.
disable-model-invocation: true
---

Report, briefly and in the owner's language:

1. The phase in `.claude/phase`.
2. Which gate artefacts exist and whether the owner accepted them (`docs/PRD.md`,
   `docs/todo.md`, `api/openapi.yaml`, `docs/architecture.md`, `docs/security-model.md`). The
   acceptance is recorded in the artefact's header (`Status: accepted by owner, <date>`).
3. Todo progress from `docs/todo.md`: counts per status, the item in progress, the next item.
4. The latest autotest run (`docs/autotests/latest.md`), load test run
   (`docs/loadtests/latest.md`) and the latest review iteration in
   `docs/reviews/`, with their verdicts.
5. The next command to run:

| Phase | Next command |
|---|---|
| `prd` | `/workflow-prd` |
| `todo` | `/workflow-todo` |
| `arch` | `/workflow-arch` |
| `scaffold`, `tests`, `implement` | `/workflow-write-code` |
| `acceptance` | `/workflow-autotests`, `/workflow-autotests-run`, `/workflow-autotests-fix` |
| `perf` | `/workflow-loadtests`, `/workflow-loadtests-run`, `/workflow-loadtests-fix` |
| `review` | `/workflow-review-code`, `/workflow-security-audit`, then `/workflow-fix` if needed |
| `release` | `/workflow-release` |

Do not change any file.
