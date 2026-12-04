"""Create or update the NovaMart agent in the Foundry project.

Run: uv run python -m novamart.setup_agent

Safe to run again. The policy vector store is found by name and reused, and only
missing files are uploaded. The agent keeps its name: a changed system prompt or
tool set becomes a new version, while an unchanged definition keeps the current
version (Foundry reuses identical definitions). The script says which happened.
"""

import sys

from azure.ai.projects import AIProjectClient
from azure.ai.projects.models import FileSearchTool, PromptAgentDefinition
from azure.core.exceptions import ClientAuthenticationError, ResourceNotFoundError
from azure.identity import DefaultAzureCredential
from openai import OpenAI

from novamart.config import REPO_ROOT, ConfigError, Settings, load_settings
from novamart.logging_setup import log_event, setup_logging

VECTOR_STORE_NAME = "novamart-policies"
DATA_DIR = REPO_ROOT / "data"
POLICY_FILES = [
    DATA_DIR / "returns_policy.pdf",
    DATA_DIR / "warranty_policy.pdf",
    DATA_DIR / "shipping_faq.docx",
]
PROMPT_FILE = REPO_ROOT / "prompts" / "system_prompt.md"


def ensure_vector_store(openai: OpenAI) -> str:
    """Return the ID of the policy vector store, creating it and uploading missing files."""
    store = next((s for s in openai.vector_stores.list() if s.name == VECTOR_STORE_NAME), None)
    if store is None:
        store = openai.vector_stores.create(name=VECTOR_STORE_NAME)
        print(f"Created vector store {VECTOR_STORE_NAME} ({store.id})")
    else:
        print(f"Reusing vector store {VECTOR_STORE_NAME} ({store.id})")

    # Vector store entries only hold file IDs; the file name lives on the file itself.
    present = set()
    for entry in openai.vector_stores.files.list(vector_store_id=store.id):
        if entry.status == "completed":
            present.add(openai.files.retrieve(entry.id).filename)

    for path in POLICY_FILES:
        if path.name in present:
            print(f"  {path.name}: already indexed")
            continue
        with path.open("rb") as fh:
            result = openai.vector_stores.files.upload_and_poll(vector_store_id=store.id, file=fh)
        if result.status != "completed":
            raise RuntimeError(f"Indexing {path.name} ended with status {result.status}")
        print(f"  {path.name}: uploaded and indexed")
        log_event("policy_file_indexed", file=path.name, vector_store_id=store.id)

    return store.id


def existing_versions(project: AIProjectClient, agent_name: str) -> set[str]:
    """Versions the agent already has; empty if the agent does not exist yet."""
    try:
        return {v.version for v in project.agents.list_versions(agent_name=agent_name)}
    except ResourceNotFoundError:
        return set()


def create_agent_version(project: AIProjectClient, settings: Settings, vector_store_id: str):
    """Publish the current system prompt and tools; Foundry returns the existing version if nothing changed."""
    definition = PromptAgentDefinition(
        model=settings.model_deployment,
        instructions=PROMPT_FILE.read_text(encoding="utf-8"),
        tools=[FileSearchTool(vector_store_ids=[vector_store_id])],
    )
    return project.agents.create_version(
        agent_name=settings.agent_name,
        definition=definition,
        description="NovaMart customer support agent: returns, warranty, shipping, order status.",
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

    changed = agent.version not in known_versions
    status = "new version" if changed else "unchanged (prompt and tools are the same)"
    print(f"Agent {agent.name} version {agent.version}: {status}, model {settings.model_deployment}")
    log_event("agent_published", agent=agent.name, version=agent.version, changed=changed, model=settings.model_deployment)
    return 0


if __name__ == "__main__":
    sys.exit(main())
