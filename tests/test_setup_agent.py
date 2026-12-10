"""setup_agent is safe to re-run and keeps the store in step with the files.

A fake OpenAI client and a fake project stand in for Foundry: no network calls.
"""

from types import SimpleNamespace as NS

import pytest
from azure.core.exceptions import ResourceNotFoundError

from novamart import setup_agent
from novamart.config import Settings


class FakeOpenAI:
    """Just enough of openai.OpenAI for ensure_vector_store, keeping state in memory."""

    def __init__(self):
        self.stores = []  # vector stores created
        self.entries = {}  # store ID -> {file ID: entry}
        self.file_names = {}  # file ID -> file name
        self.contents = {}  # file ID -> bytes Foundry holds
        self.uploads = []  # file names uploaded, in order
        self.deleted = []  # file IDs removed
        self.vector_stores = NS(
            list=lambda: list(self.stores),
            create=self._create_store,
            files=NS(list=self._list_entries, upload_and_poll=self._upload, delete=self._delete_entry),
        )
        self.files = NS(
            retrieve=lambda file_id: NS(id=file_id, filename=self.file_names[file_id]),
            content=lambda file_id: NS(read=lambda: self.contents[file_id]),
            delete=lambda file_id: self.deleted.append(file_id),
        )

    def _create_store(self, name):
        store = NS(id=f"vs_{len(self.stores) + 1}", name=name)
        self.stores.append(store)
        self.entries[store.id] = {}
        return store

    def _list_entries(self, vector_store_id):
        return list(self.entries[vector_store_id].values())

    def _upload(self, vector_store_id, file):
        name, data = file
        file_id = f"file_{len(self.file_names) + 1}"
        self.file_names[file_id] = name
        self.contents[file_id] = data
        entry = NS(id=file_id, status="completed")
        self.entries[vector_store_id][file_id] = entry
        self.uploads.append(name)
        return entry

    def _delete_entry(self, file_id, vector_store_id):
        del self.entries[vector_store_id][file_id]

    def entry_for(self, name):
        store_id = self.stores[0].id
        return next(e for e in self.entries[store_id].values() if self.file_names[e.id] == name)


@pytest.fixture
def policy_files(tmp_path, monkeypatch):
    """Two small policy files in a temp folder, so tests can edit them."""
    files = []
    for name in ["returns_policy.pdf", "shipping_faq.docx"]:
        path = tmp_path / name
        path.write_bytes(f"original {name}".encode())
        files.append(path)
    monkeypatch.setattr(setup_agent, "POLICY_FILES", files)
    return files


def test_first_run_creates_store_and_uploads_all_files(policy_files, capsys):
    fake = FakeOpenAI()
    store_id = setup_agent.ensure_vector_store(fake)
    assert [s.name for s in fake.stores] == [setup_agent.VECTOR_STORE_NAME]
    assert store_id == fake.stores[0].id
    assert fake.uploads == [p.name for p in policy_files]
    assert fake.contents[fake.entry_for("returns_policy.pdf").id] == policy_files[0].read_bytes()


def test_second_run_reuses_store_and_uploads_nothing(policy_files, capsys):
    fake = FakeOpenAI()
    first = setup_agent.ensure_vector_store(fake)
    fake.uploads.clear()
    assert setup_agent.ensure_vector_store(fake) == first
    assert len(fake.stores) == 1
    assert fake.uploads == []


def test_edited_file_is_reindexed_and_old_copy_removed(policy_files, capsys):
    fake = FakeOpenAI()
    setup_agent.ensure_vector_store(fake)
    old_id = fake.entry_for("returns_policy.pdf").id
    policy_files[0].write_bytes(b"edited returns policy")
    fake.uploads.clear()
    setup_agent.ensure_vector_store(fake)
    assert fake.uploads == ["returns_policy.pdf"]
    assert old_id in fake.deleted
    assert fake.contents[fake.entry_for("returns_policy.pdf").id] == b"edited returns policy"
    assert "re-indexed (content changed)" in capsys.readouterr().out


def test_failed_entry_is_indexed_again(policy_files, capsys):
    fake = FakeOpenAI()
    setup_agent.ensure_vector_store(fake)
    fake.entry_for("returns_policy.pdf").status = "failed"
    fake.uploads.clear()
    setup_agent.ensure_vector_store(fake)
    assert fake.uploads == ["returns_policy.pdf"]


def test_missing_entry_is_uploaded(policy_files, capsys):
    fake = FakeOpenAI()
    store_id = setup_agent.ensure_vector_store(fake)
    del fake.entries[store_id][fake.entry_for("shipping_faq.docx").id]
    fake.uploads.clear()
    setup_agent.ensure_vector_store(fake)
    assert fake.uploads == ["shipping_faq.docx"]


class FakeProject:
    """Just enough of AIProjectClient.agents for the version functions."""

    def __init__(self, versions=None):
        self.versions = versions  # None means the agent does not exist yet
        self.created = []
        self.agents = NS(list_versions=self._list_versions, create_version=self._create_version)

    def _list_versions(self, agent_name):
        if self.versions is None:
            raise ResourceNotFoundError("agent not found")
        return [NS(version=v) for v in self.versions]

    def _create_version(self, **kwargs):
        self.created.append(kwargs)
        return NS(name=kwargs["agent_name"], version="7", metadata=kwargs["metadata"])


SETTINGS = Settings(project_endpoint="https://example.test", model_deployment="gpt-5-mini", agent_name="novamart-test")


def test_existing_versions_of_a_new_agent_is_empty():
    assert setup_agent.existing_versions(FakeProject(versions=None), "novamart-test") == set()


def test_existing_versions_lists_known_versions():
    assert setup_agent.existing_versions(FakeProject(versions=["5", "6"]), "novamart-test") == {"5", "6"}


def test_agent_version_uses_prompt_model_store_and_prompt_hash():
    project = FakeProject()
    setup_agent.create_agent_version(project, SETTINGS, "vs_42")
    call = project.created[0]
    definition = call["definition"]
    prompt = setup_agent.PROMPT_FILE.read_text(encoding="utf-8")
    assert call["agent_name"] == "novamart-test"
    assert definition.model == "gpt-5-mini"
    assert definition.instructions == prompt
    assert definition.tools[0].vector_store_ids == ["vs_42"]
    assert [tool.name for tool in definition.tools[1:]] == ["get_order_status", "escalate_to_human", "list_my_orders", "cancel_order"]
    assert call["metadata"] == {"prompt_sha256": setup_agent.sha256_of(prompt.encode("utf-8"))[:12]}


class _Context:
    """A stand-in client usable in a `with` block."""

    def __init__(self, *_args, **_kwargs):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def get_openai_client(self):
        return _Context()


def test_setup_failure_prints_one_line_and_exits_1(monkeypatch, capsys):
    def failed_indexing(_openai):
        raise RuntimeError("Indexing returns_policy.pdf ended with status failed")

    monkeypatch.setattr(setup_agent, "load_settings", lambda: SETTINGS)
    monkeypatch.setattr(setup_agent, "setup_logging", lambda: None)
    monkeypatch.setattr(setup_agent, "DefaultAzureCredential", _Context)
    monkeypatch.setattr(setup_agent, "AIProjectClient", _Context)
    monkeypatch.setattr(setup_agent, "ensure_vector_store", failed_indexing)
    assert setup_agent.main() == 1
    err = capsys.readouterr().err
    assert err.startswith("Setup failed: RuntimeError: Indexing returns_policy.pdf")
    assert "Traceback" not in err
