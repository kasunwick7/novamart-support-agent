"""setup_agent is safe to re-run: a fake OpenAI client stands in for Foundry."""

from types import SimpleNamespace as NS

from novamart import setup_agent


class FakeOpenAI:
    """Just enough of openai.OpenAI for ensure_vector_store, keeping state in memory."""

    def __init__(self):
        self.stores = []  # vector stores created
        self.file_names = {}  # file ID -> file name
        self.store_files = {}  # store ID -> file IDs in that store
        self.uploads = []  # file names uploaded, in order
        self.vector_stores = NS(
            list=lambda: list(self.stores),
            create=self._create_store,
            files=NS(list=self._list_store_files, upload_and_poll=self._upload),
        )
        self.files = NS(retrieve=lambda file_id: NS(id=file_id, filename=self.file_names[file_id]))

    def _create_store(self, name):
        store = NS(id=f"vs_{len(self.stores) + 1}", name=name)
        self.stores.append(store)
        self.store_files[store.id] = []
        return store

    def _list_store_files(self, vector_store_id):
        return [NS(id=file_id, status="completed") for file_id in self.store_files[vector_store_id]]

    def _upload(self, vector_store_id, file):
        name = file.name.replace("\\", "/").rsplit("/", 1)[-1]
        file_id = f"file_{len(self.file_names) + 1}"
        self.file_names[file_id] = name
        self.store_files[vector_store_id].append(file_id)
        self.uploads.append(name)
        return NS(id=file_id, status="completed")


def test_first_run_creates_store_and_uploads_all_policy_files(capsys):
    fake = FakeOpenAI()
    store_id = setup_agent.ensure_vector_store(fake)
    assert [s.name for s in fake.stores] == [setup_agent.VECTOR_STORE_NAME]
    assert store_id == fake.stores[0].id
    assert sorted(fake.uploads) == sorted(p.name for p in setup_agent.POLICY_FILES)


def test_second_run_reuses_store_and_uploads_nothing(capsys):
    fake = FakeOpenAI()
    first = setup_agent.ensure_vector_store(fake)
    uploads_after_first = len(fake.uploads)
    second = setup_agent.ensure_vector_store(fake)
    assert second == first
    assert len(fake.stores) == 1
    assert len(fake.uploads) == uploads_after_first


def test_only_missing_files_are_uploaded(capsys):
    fake = FakeOpenAI()
    store_id = setup_agent.ensure_vector_store(fake)
    # Simulate one file lost from the store; the next run re-uploads only that one.
    fake.store_files[store_id].pop()
    fake.uploads.clear()
    setup_agent.ensure_vector_store(fake)
    assert len(fake.uploads) == 1
