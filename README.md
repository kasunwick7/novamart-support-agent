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
uv run python -m novamart.chat --debug   # also show file searches, cited files, tokens and latency
```

Type `quit` to leave. Policy answers end with `Source: <file>`, built from the agent's file search citations. If a model call fails or returns no answer, the customer gets a short apology pointing to the Help Centre and the chat continues. Logs are JSON lines in `logs/novamart.log`, with the conversation ID on every line and emails masked.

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
| `novamart/chat.py` | CLI chat loop and `--debug` activity view |
| `prompts/system_prompt.md` | The agent's instructions |
| `prompts/CHANGELOG.md` | Every prompt change made because a check failed |
| `data/knowledge/` | Policy documents: the only files uploaded to the vector store |
| `data/orders.json` | Fictional orders, read only by `get_order_status` in code; never uploaded |
| `evals/inputs/` | Sample questions and the injection test message, unchanged from the brief's materials |
| `tests/` | Unit tests (fake clients, no model calls); `test_live_*.py` run against Foundry |
| `tests/conftest.py` | The `--runs N` option for repeated live checks |
| `pyproject.toml`, `uv.lock` | Python 3.12 project, dependencies and their exact versions |
