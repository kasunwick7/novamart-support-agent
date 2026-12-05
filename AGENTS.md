<!-- bmad:context -->
<!-- Verified 2026-12-04 against 6e99396. Managed by bmad-project-context; edits inside this block are replaced on refresh. Keep anything you want preserved outside the markers. -->

## novamart-support-agent

Customer support agent for NovaMart, a fictional electronics store, on Microsoft Foundry in Python: one agent with file search over policy documents, `get_order_status`, `escalate_to_human` and `list_my_orders` tools, guardrails, and an evaluation suite. Graded take-home: the author must explain and change any part live in a debrief. The build plan and agreed decisions live outside this repo in `../docs/PLAN.md`.

## Policy

- Never commit secrets. Endpoint and deployment names go in git-ignored `.env`; commit `.env.example` with placeholders only.
- Never sign in to Azure or the portal yourself; ask the author to run `az login --tenant 3riveinterview.onmicrosoft.com`. Code authenticates with `DefaultAzureCredential`, never API keys.
- Never copy or quote the candidate brief (`../docs/brief/`) into this repo — the materials are confidential. Policy documents, `orders.json` and test questions from `../data/` may be copied in.
- Stay in scope: one agent behind a CLI. Never add a web UI, API server, extra vector database, multi-agent orchestration, containers or long-term memory; raise it with the author instead.
- Every system-prompt change made because an eval case failed gets an entry in `prompts/CHANGELOG.md`: the failed case, the change, the result after.
- Commit once per PLAN.md build step, with a clear message, after the author's go-ahead.

## Where things are

- Before starting a build step, read its entry and the decisions table in `../docs/PLAN.md`.
- Originals of policy documents, orders and test inputs: `../data/`. In this repo: policy documents in `data/knowledge/` (the only folder uploaded to the vector store), orders in `data/orders.json` (never uploaded), test inputs in `evals/inputs/`.

## Running and verifying

- Python 3.12, managed by uv: run everything as `uv run ...` (`uv run pytest`), never bare `python` or `pytest`, which run outside the project environment. TODO: `pyproject.toml` does not exist yet; verify on first refresh.
- Unit tests for tools and validators make no model calls. Anything that calls Foundry needs the author's `az login` session first.

## Conventions that differ from defaults

- Run our own tool-call loop; never enable the SDK's automatic function calling — every step must be explainable and logged.
- Trust state (verified email, failed lookup attempts) lives in code, never in the prompt or model memory.
- `get_order_status` gives one identical reply for an unknown order and a wrong email; never distinct errors, which allow enumeration.
- Tool errors go back to the model as structured JSON, never a stack trace. Mask customer emails in logs.
- Build in small steps the author can follow, explaining each concept; no large unexplained code drops.

<!-- /bmad:context -->
