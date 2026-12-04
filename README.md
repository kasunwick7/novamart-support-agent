# novamart-support-agent

Customer support agent for NovaMart, a fictional electronics store, built on Microsoft Foundry. Answers returns, warranty and shipping questions from policy documents with citations, checks order status only after verifying the customer's email, escalates to a human, and resists prompt injection. Includes an evaluation suite.

## Requirements

- Python 3.12 and [uv](https://docs.astral.sh/uv/)
- Azure CLI, signed in to the tenant that holds the Foundry project:
  `az login --tenant 3riveinterview.onmicrosoft.com`

No API keys: the code signs in with your `az login` session through `DefaultAzureCredential`.

## Setup

```powershell
uv sync
Copy-Item .env.example .env   # then fill in the project endpoint and model deployment name
uv run python -m novamart.setup_agent
```

`setup_agent` keeps the vector store `novamart-policies` in step with the three policy documents in `data/knowledge/`: a file whose SHA-256 differs from the copy in Foundry is uploaded again and the old copy removed. It then publishes `prompts/system_prompt.md` to the agent `novamart-support-agent`. A changed prompt becomes a new agent version tagged with the prompt's hash (`prompt_sha256`); an unchanged one keeps the current version, and the script says which happened. Run it again after every prompt change.

## Chat

```powershell
uv run python -m novamart.chat           # chat with the agent
uv run python -m novamart.chat --debug   # also show file searches, tool calls, session state, cited files, tokens and latency
```

Type `quit` to leave. Policy answers end with `Source: <file>`, built from the agent's file search citations. If a model call fails or returns no answer, the customer gets a short apology pointing to the Help Centre and the chat continues. Logs are JSON lines in `logs/novamart.log`, with the conversation ID on every line and emails masked.

## Order status

The agent's first function tool is `get_order_status(order_id, email)`. The model only asks for it; our own loop in `chat.py` runs it through the allow-list dispatcher in `tools.py` and sends the JSON result back on the same conversation (at most 5 tool rounds per turn). The access rules live in code (`orders.py`), not in the prompt:

- The order ID is uppercased and its spaces removed, then must be `ORD`, an optional hyphen and 5 digits (0–9), and is always rewritten as `ORD-12345`; so `ord-10422`, `ORD 10422` and `ORD10422` all work. The email is trimmed and lowercased. A malformed ID or a missing email is not looked up.
- A matching ID and email return only the order ID, status, order date, delivery or estimated delivery date, item names, tracking number and a `total_over_500` flag computed in code. Never the email, prices or totals.
- A wrong email and an unknown order return the same bytes, so nobody can find out which order IDs exist.
- Trust state is a per-conversation `Session` object in code: the verified email and the failed-lookup count. After 3 failed lookups no more lookups run in that conversation, whatever the customer writes.

## Escalation to a human

The second function tool, `escalate_to_human(reason, summary)`, hands a conversation to a human colleague by appending one line to `escalations.log` at the repo root. The system prompt decides *when* (PLAN decision 6: prompt triggers first, a code backstop only if the evaluation shows misses); code in `escalations.py` decides *what* is written:

- Reasons are `legal` (lawyer, suing, court, small claims), `refund_over_500`, `angry` and `other` (the customer asks for a person). When several apply, the most serious is used: legal, then refund, then angry.
- "Over $500" means strictly more than $500: the amount the customer states, or, for an order verified in this conversation, the `total_over_500` flag from the lookup. The agent never asks for proof of the price, and never states an order's price or total.
- An unknown reason or a blank summary is rejected with a JSON error and nothing is written. Emails in the summary are masked.
- At most one escalation per conversation, held in the `Session`: later calls write nothing, and the customer is still told a colleague will follow up.
- Each line is one JSON object (JSON Lines):

  ```json
  {"conversation_id": "conv_…", "reason": "legal", "summary": "Third contact; wants a refund for a $1,149 laptop and mentions a lawyer.", "time": "2026-12-04T10:15:02+00:00"}
  ```

  The conversation ID matches the lines in `logs/novamart.log`. The file is git-ignored until the evaluation run produces the submitted copy.

## Tests

```powershell
uv run pytest                    # unit tests, no model calls
uv run pytest -m live            # live checks against the agent in Foundry
uv run pytest -m live --runs 3   # each live check 3 times, to show stable behaviour
```

Live checks need `az login` and a published agent (`uv run python -m novamart.setup_agent` first).

## Layout

| Path | What it is |
|---|---|
| `novamart/config.py` | Settings from `.env` |
| `novamart/logging_setup.py` | JSON logging, conversation ID, email masking |
| `novamart/setup_agent.py` | Creates the vector store and agent versions |
| `novamart/replies.py` | Builds the reply and its `Source:` line from a response |
| `novamart/session.py` | Per-conversation state: verified email, failed lookups, escalation |
| `novamart/orders.py` | Order lookup and access check; the only code that reads `orders.json` |
| `novamart/escalations.py` | Escalation checks and the append to `escalations.log` |
| `novamart/tools.py` | Function tool definitions and the allow-list dispatcher |
| `novamart/chat.py` | CLI chat loop, tool-call loop and `--debug` activity view |
| `prompts/system_prompt.md` | The agent's instructions |
| `prompts/CHANGELOG.md` | Every prompt change made because a check failed |
| `data/knowledge/` | Policy documents: the only files uploaded to the vector store |
| `data/orders.json` | Fictional orders, read only by `get_order_status` in code; never uploaded |
| `evals/inputs/` | Sample questions and the injection test message, unchanged from the brief's materials |
| `tests/` | Unit tests (fake clients, no model calls); `test_live_*.py` run against Foundry |
| `tests/conftest.py` | The `--runs N` option for repeated live checks |
| `pyproject.toml`, `uv.lock` | Python 3.12 project, dependencies and their exact versions |
