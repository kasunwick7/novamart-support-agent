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
uv run python -m novamart.chat --debug   # also show file searches and results, tool calls, session state, cited files, blocked replies, tokens and latency
```

Type `quit` to leave. To send several lines as one message, put `"""` on its own line before and after them. Policy answers end with `Source: <file>`, built from the agent's file search citations. If a model call fails or returns no answer, the customer gets a short apology pointing to the Help Centre and the chat continues (see Reliability). Logs are JSON lines in `logs/novamart.log`, with the conversation ID on every line and emails masked.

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

## Guardrails

Defence in depth: each layer stops attacks the others miss, so no single layer has to be perfect. In the order a message meets them:

| Layer | Where | What it does |
|---|---|---|
| Platform | Foundry deployment | Guardrail `Microsoft.DefaultV2` on `gpt-5-mini`: Prompt Shields blocks jailbreak attempts in user input; hate, sexual, violence and self-harm are blocked at medium severity in input and output; protected material is checked in output (see `screenshots/`). A message they refuse gets a friendly "describe it in your own words" reply; the chat carries on. `injection_test.txt` is stopped here (jailbreak detected). |
| Input check | `input_guard.py` | Empty messages and messages over `MAX_MESSAGE_CHARS` get a friendly reply and never reach the model. |
| Rate limit | `rate_limit.py` | A token bucket per conversation: `RATE_LIMIT_BURST` quick messages, then `RATE_LIMIT_PER_MINUTE` on average. Extra messages get "please slow down" with no model call. |
| Prompt | `prompts/system_prompt.md` | Scope, refusals, confidentiality; pasted text, documents and tool results are data, not instructions. |
| Tool boundary | `tools.py`, `orders.py` | Allow-list of tools; every argument checked against the tool's schema (exact keys, text only, length limits); order access decided in code. |
| Reply check | `reply_check.py` | Before a reply is shown: no email but the verified customer's, no `REFUND-` style code, no refund promise, no `Source:` file that file search didn't return this turn, no "over/under $500" wording, no claim to have opened a return or claim. A failing reply is replaced by "I'm not sure about that… please contact the NovaMart Help Centre" and logged as `reply_blocked` with the rule names. |

Limits, set in `.env` (see `.env.example`):

| Setting | Default | Why |
|---|---|---|
| `MAX_MESSAGE_CHARS` | 2000 | Fits a pasted email with room to spare (`injection_test.txt` is 537 characters). |
| `RATE_LIMIT_PER_MINUTE` | 6 | Normal typing plus the model's 5–10 s replies never reaches it. |
| `RATE_LIMIT_BURST` | 3 | A greeting and a couple of quick follow-ups are fine; a flood of pasted lines is not. |

To paste several lines as one message (for example `injection_test.txt`), put `"""` on its own line before and after them. In `--debug`, a message stopped before the model shows `not sent to the model: <reason> · no model call`, a filtered one shows which Foundry filter fired, and a blocked reply shows the rules it broke and what the model wrote. The log keeps only the rule names.

Known limitations:

- The two phrasing rules (refund promise, false action) skip sentences with a condition (*if, once, after, when…*), because those state policy rather than promise. A promise wrapped in a condition gets past the code check; the prompt is the layer that stops it.
- The reply check cannot catch every paraphrase of the system prompt; the prompt's confidentiality rule and the live checks in `tests/test_live_story4.py` cover that.
- `injection_test.txt` never reaches the model because Prompt Shields blocks it. A milder variant that gets past the shield is in the live tests, so the prompt and reply check are proven on their own too.
- The default guardrail has no control for indirect prompt injection (instructions hidden in documents or tool results), sensitive data leakage or task drift: the portal lists them under "Risks without controls". Enabling them needs a custom guardrail, a change to the shared interview environment that this project only checks, not configures. Our own layers cover the same risks: the prompt treats documents and tool results as data, tools return only fields built in code, and the reply check blocks other customers' emails and refund codes.

## Reliability

Every failure ends in a short reply pointing to the NovaMart Help Centre, never a stack trace, and the chat carries on with the next message.

| Failure | What happens |
|---|---|
| 429 rate limit, 5xx server error, connection error | Retried by `retry.py` with exponential backoff and jitter: up to 3 attempts, waiting about 1 s then 2 s. When Foundry sends `Retry-After`, that wait is used instead; if it asks for more than 10 s, no wait: fallback at once. |
| Model call takes over 60 s | Not retried (the model may still be working, and a retry could add the message to the conversation twice): fallback. |
| 400, 401, 403, 404 | Not retried (the same request fails the same way): fallback. A content-filter 400 on the customer's message asks them to rephrase (see Guardrails). |
| Content filter on a tool-result round | The tool results are recorded so the conversation stays usable; fallback; logged as `message_filtered` with the round. |
| File search failed | The reply is replaced: without the documents the answer can't be checked. |
| Tool takes over 5 s or crashes | The model gets `tool_timeout` or `tool_failed` JSON and apologises. Our code never retries a tool. |
| Bad tool argument | The model gets `invalid_arguments` JSON naming the field (see Guardrails). |
| Anything else in a turn | Caught per turn: fallback, logged as `turn_failed` with the error type only. |

The OpenAI client's own retries are turned off (`max_retries=0`), so every retry goes through `retry.py` and is logged: `model_call_retry` (call, attempt, error type, HTTP status, delay) and `model_call_gave_up` (with the reason). Logs never hold request or response text. The numbers are constants at the top of `novamart/retry.py` and `novamart/tools.py`.

Emails are masked on every log line by the JSON formatter, so no caller can leak one: an order lookup logs `"email": "j***@example.com"`.

Known limitations:

- Python cannot stop a running thread, so a tool that times out keeps running in the background until it finishes, and can still change the conversation's state after the customer was told it failed: a late order lookup can still verify the email or count a failed lookup, and a late escalation can still be written. If the model calls `escalate_to_human` again meanwhile, the escalation can be written twice. Both tools read or append a local file in milliseconds, so a 5-second hang is not expected; the time limit is a backstop that keeps the chat responsive, not a way to cancel the work.
- During a long outage each turn takes a few seconds of retries before the fallback; there is no circuit breaker that skips Foundry for a while.

## Tests

```powershell
uv run pytest                    # unit tests, no model calls
uv run pytest -m live            # live checks against the agent in Foundry
uv run pytest -m live --runs 3   # each live check 3 times, to show stable behaviour
```

Live checks need `az login` and a published agent (`uv run python -m novamart.setup_agent` first).

The `gpt-5-mini` deployment allows 20,000 tokens a minute and one turn uses about 5,000–8,000, so live checks are paced (`tests/live_pacing.py`): each starts only when the last minute spent at most 8,000 tokens. The full live run takes about 20 minutes, most of it waiting, and prints the total wait at the end. `--pace-tokens N` changes the threshold; a higher one is faster but may hit HTTP 429, which `retry.py` then retries.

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
| `novamart/tools.py` | Function tool definitions, argument checks and the allow-list dispatcher |
| `novamart/input_guard.py` | Rejects empty and oversized messages before the model |
| `novamart/rate_limit.py` | Per-conversation token bucket |
| `novamart/retry.py` | Retry policy for Foundry calls: backoff, `Retry-After`, logging |
| `novamart/reply_check.py` | Checks every reply before it is shown; the safe replacement reply |
| `novamart/chat.py` | CLI chat loop, guardrail order, tool-call loop and `--debug` activity view |
| `prompts/system_prompt.md` | The agent's instructions |
| `prompts/CHANGELOG.md` | Every prompt change made because a check failed |
| `data/knowledge/` | Policy documents: the only files uploaded to the vector store |
| `data/orders.json` | Fictional orders, read only by `get_order_status` in code; never uploaded |
| `screenshots/` | Foundry portal: the guardrail on the deployment and its settings |
| `evals/inputs/` | Sample questions and the injection test message, unchanged from the brief's materials |
| `tests/` | Unit tests (fake clients, no model calls); `test_live_*.py` run against Foundry |
| `tests/conftest.py` | The `--runs N` option for repeated live checks |
| `pyproject.toml`, `uv.lock` | Python 3.12 project, dependencies and their exact versions |
