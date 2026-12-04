"""Create or update the NovaMart agent in the Foundry project.

Run: uv run python -m novamart.setup_agent

Safe to run again. The policy vector store is found by name and reused; only
missing or changed files (by SHA-256) are uploaded. The agent keeps its name: a changed system prompt or
tool set becomes a new version, while an unchanged definition keeps the current
version (Foundry reuses identical definitions). The script says which happened.
"""

import hashlib
import logging
import sys

from azure.ai.projects import AIProjectClient
from azure.ai.projects.models import FileSearchTool, PromptAgentDefinition
from azure.core.exceptions import ClientAuthenticationError, HttpResponseError, ResourceNotFoundError
from azure.identity import DefaultAzureCredential
from openai import APIError, OpenAI

from novamart.config import REPO_ROOT, ConfigError, Settings, load_settings
from novamart.logging_setup import log_event, setup_logging
from novamart.tools import FUNCTION_TOOLS

VECTOR_STORE_NAME = "novamart-policies"
# Only files in data/knowledge/ go to the vector store. orders.json stays in
# data/ so file search can never return customer emails or orders.
KNOWLEDGE_DIR = REPO_ROOT / "data" / "knowledge"
POLICY_FILES = [
    KNOWLEDGE_DIR / "returns_policy.pdf",
    KNOWLEDGE_DIR / "warranty_policy.pdf",
    KNOWLEDGE_DIR / "shipping_faq.docx",
]
PROMPT_FILE = REPO_ROOT / "prompts" / "system_prompt.md"


def sha256_of(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def ensure_vector_store(openai: OpenAI) -> str:
    """Return the ID of the policy vector store, indexing any policy file that is missing or changed.

    A file counts as indexed only if the copy Foundry holds has the same SHA-256 as
    the local file. Foundry ignores attributes and metadata on vector stores, so the
    hash is computed from the downloaded copy: no stored state that could drift.
    A changed file is uploaded again and its old copies are removed, so an edited
    policy can never be answered from stale text.
    """
    store = next((s for s in openai.vector_stores.list() if s.name == VECTOR_STORE_NAME), None)
    if store is None:
        store = openai.vector_stores.create(name=VECTOR_STORE_NAME)
        print(f"Created vector store {VECTOR_STORE_NAME} ({store.id})")
    else:
        print(f"Reusing vector store {VECTOR_STORE_NAME} ({store.id})")

    # Vector store entries only hold file IDs; the file name lives on the file itself.
    # Only completed entries count: a failed or unfinished one is indexed again.
    indexed: dict[str, list] = {}
    for entry in openai.vector_stores.files.list(vector_store_id=store.id):
        if entry.status == "completed":
            indexed.setdefault(openai.files.retrieve(entry.id).filename, []).append(entry)

    for path in POLICY_FILES:
        data = path.read_bytes()
        digest = sha256_of(data)
        old_entries = indexed.get(path.name, [])
        if any(sha256_of(openai.files.content(entry.id).read()) == digest for entry in old_entries):
            print(f"  {path.name}: already indexed")
            continue
        result = openai.vector_stores.files.upload_and_poll(vector_store_id=store.id, file=(path.name, data))
        if result.status != "completed":
            raise RuntimeError(f"Indexing {path.name} ended with status {result.status}")
        for entry in old_entries:  # the outdated copies, removed only once the new one is indexed
            openai.vector_stores.files.delete(entry.id, vector_store_id=store.id)
            openai.files.delete(entry.id)  # a store entry's ID is the uploaded file's ID
        print(f"  {path.name}: {'re-indexed (content changed)' if old_entries else 'uploaded and indexed'}")
        log_event("policy_file_indexed", file=path.name, sha256=digest[:12], replaced=len(old_entries))

    return store.id


def existing_versions(project: AIProjectClient, agent_name: str) -> set[str]:
    """Versions the agent already has; empty if the agent does not exist yet."""
    try:
        return {v.version for v in project.agents.list_versions(agent_name=agent_name)}
    except ResourceNotFoundError:
        return set()


def create_agent_version(project: AIProjectClient, settings: Settings, vector_store_id: str):
    """Publish the current system prompt and tools; Foundry returns the existing version if nothing changed.

    The version carries the first 12 hex digits of the prompt's SHA-256, so the portal
    and prompts/CHANGELOG.md can name the exact prompt text a version runs.
    """
    instructions = PROMPT_FILE.read_text(encoding="utf-8")
    definition = PromptAgentDefinition(
        model=settings.model_deployment,
        instructions=instructions,
        # File search for policy answers, plus our function tools. The model only asks
        # for a function tool; novamart.tools runs it in code (see chat.run_turn).
        tools=[FileSearchTool(vector_store_ids=[vector_store_id]), *FUNCTION_TOOLS],
    )
    return project.agents.create_version(
        agent_name=settings.agent_name,
        definition=definition,
        description="NovaMart customer support agent: returns, warranty, shipping, order status.",
        metadata={"prompt_sha256": sha256_of(instructions.encode("utf-8"))[:12]},
    )


def main() -> int:
    setup_logging()
    try:
        settings = load_settings()
    except ConfigError as exc:
        print(exc, file=sys.stderr)
        return 1

    try:
        with (
            DefaultAzureCredential() as credential,
            AIProjectClient(endpoint=settings.project_endpoint, credential=credential) as project,
            project.get_openai_client() as openai,
        ):
            vector_store_id = ensure_vector_store(openai)
            known_versions = existing_versions(project, settings.agent_name)
            agent = create_agent_version(project, settings, vector_store_id)
    except ClientAuthenticationError:
        print("Not signed in to Azure. Run: az login --tenant 3riveinterview.onmicrosoft.com", file=sys.stderr)
        return 1
    except (HttpResponseError, APIError, RuntimeError, OSError) as exc:
        # Wrong endpoint, missing role, failed indexing or a missing policy file: one clear line.
        print(f"Setup failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        log_event("setup_failed", level=logging.ERROR, error=type(exc).__name__)
        return 1

    changed = agent.version not in known_versions
    status = "new version" if changed else "unchanged (prompt and tools are the same)"
    prompt_hash = (agent.metadata or {}).get("prompt_sha256", "?")
    print(f"Agent {agent.name} version {agent.version}: {status}, model {settings.model_deployment}, prompt {prompt_hash}")
    log_event(
        "agent_published",
        agent=agent.name,
        version=agent.version,
        changed=changed,
        model=settings.model_deployment,
        prompt_sha256=prompt_hash,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
