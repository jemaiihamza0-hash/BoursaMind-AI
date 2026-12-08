import os

import pytest

from app.vector_store import open_persistent_client


@pytest.mark.skipif(os.name != "nt", reason="The stdio-sized HNSW cache limit only exists on Windows")
def test_more_collections_than_default_windows_cache_stay_queryable(tmp_path):
    # Regression (M02): with the default limit (512 // 5 = 102 cached indexes) evicted
    # indexes failed to reload with "Nothing found on disk" (74 errors on this scenario).
    client = open_persistent_client(tmp_path)
    collections = []
    for i in range(130):
        collection = client.create_collection(f"col-{i:04d}", configuration={"hnsw": {"space": "cosine"}})
        collection.add(ids=[f"{i}-a", f"{i}-b"], embeddings=[[1.0, float(i)], [0.5, 2.0]], documents=["a", "b"])
        collections.append(collection)
    for _ in range(2):
        for collection in collections:
            assert collection.query(query_embeddings=[[1.0, 0.0]], n_results=1)["ids"][0]


def test_store_lock_is_exclusive_and_released(tmp_path):
    import pytest

    from app.vector_store import store_lock

    with store_lock(tmp_path):
        with pytest.raises(TimeoutError):
            with store_lock(tmp_path, timeout=0.2):
                pass
    with store_lock(tmp_path, timeout=0.2):
        pass
