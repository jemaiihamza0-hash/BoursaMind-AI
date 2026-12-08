"""Single entry point for opening ChromaDB persistent stores.

On Windows, Chroma sizes its in-memory HNSW index cache from the C runtime stdio limit
(``msvcrt._getmaxstdio() // 5``), which defaults to 512, i.e. about 102 indexes. Beyond
that, evicted indexes fail to reload with "Error creating hnsw segment reader: Nothing
found on disk". Raising the limit before the client is created enlarges that cache.
This is a mitigation: stores with one collection per document still need consolidation.
"""

import os
from pathlib import Path

WINDOWS_STDIO_LIMIT = 2048  # Upper bound accepted by msvcrt._setmaxstdio.


def raise_windows_index_cache_limit():
    if os.name != "nt":
        return None
    import ctypes

    runtime = ctypes.windll.msvcrt
    if runtime._getmaxstdio() < WINDOWS_STDIO_LIMIT:
        runtime._setmaxstdio(WINDOWS_STDIO_LIMIT)
    return runtime._getmaxstdio()


def open_persistent_client(path, **kwargs):
    import chromadb

    raise_windows_index_cache_limit()
    return chromadb.PersistentClient(path=str(Path(path)), **kwargs)
