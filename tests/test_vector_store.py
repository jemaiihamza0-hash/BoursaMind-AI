import os

import pytest

from app.vector_store import raise_windows_index_cache_limit


@pytest.mark.skipif(os.name != "nt", reason="The stdio-sized HNSW cache limit only exists on Windows")
def test_windows_index_cache_limit_is_raised_for_legacy_stores():
    # Legacy per-document stores (read once by consolidate) need more than the default
    # 512 // 5 = 102 cached indexes. Per-document indexes stay unreliable even then
    # (intermittent "Nothing found on disk"), hence the single collector corpus.
    assert raise_windows_index_cache_limit() == 2048


def test_store_lock_is_exclusive_and_released(tmp_path):
    import pytest

    from app.vector_store import store_lock

    with store_lock(tmp_path):
        with pytest.raises(TimeoutError):
            with store_lock(tmp_path, timeout=0.2):
                pass
    with store_lock(tmp_path, timeout=0.2):
        pass
