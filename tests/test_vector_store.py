import os

import pytest

from app.retrieval.vector_store import raise_windows_index_cache_limit


@pytest.mark.skipif(os.name != "nt", reason="The stdio-sized HNSW cache limit only exists on Windows")
def test_windows_index_cache_limit_is_raised_for_legacy_stores():
    # Legacy per-document stores (read once by consolidate) need more than the default
    # 512 // 5 = 102 cached indexes. Per-document indexes stay unreliable even then
    # (intermittent "Nothing found on disk"), hence the single collector corpus.
    assert raise_windows_index_cache_limit() == 2048


def test_store_lock_is_exclusive_and_released(tmp_path):
    import pytest

    from app.retrieval.vector_store import store_lock

    with store_lock(tmp_path):
        with pytest.raises(TimeoutError):
            with store_lock(tmp_path, timeout=0.2):
                pass
    with store_lock(tmp_path, timeout=0.2):
        pass


def test_store_reader_keeps_a_warm_view_until_another_process_writes(tmp_path):
    import subprocess
    import sys

    import chromadb

    from app.retrieval.vector_store import StoreReader, open_persistent_client

    store = tmp_path / "vectors"
    writer = open_persistent_client(store).get_or_create_collection("col")
    writer.add(ids=["a"], embeddings=[[1.0, 0.0]], documents=["a"])
    reader = StoreReader(store)
    first = reader.client()
    assert reader.client() is first  # no write: the warm view (and its loaded index) is kept
    code = ("import chromadb,sys; c=chromadb.PersistentClient(path=sys.argv[1]).get_collection('col');"
            "c.add(ids=['b'], embeddings=[[0.0, 1.0]], documents=['b'])")
    subprocess.run([sys.executable, "-c", code, str(store)], check=True)
    second = reader.client()
    assert second is not first
    assert second.get_collection("col").count() == 2
    assert isinstance(second, chromadb.api.ClientAPI)
