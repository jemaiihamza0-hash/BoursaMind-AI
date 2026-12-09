"""Single entry point for opening ChromaDB persistent stores.

Layout: Collector content lives in one collection (see collector_sync.CORPUS). Stores with
one collection per document hit two Chroma limits on Windows: the HNSW index cache is sized
from the C runtime stdio limit (``msvcrt._getmaxstdio() // 5``, about 102 indexes by default,
409 once raised below), and small per-document indexes fail to reload ("Error creating hnsw
segment reader: Nothing found on disk"). The limit is still raised for legacy stores.

Concurrency: Chroma's local client keeps an in-memory view of the store. A client opened
in another process before or during a write sees a stale view and fails ("Error finding
id"); a client opened after the write sees it fully. Writers therefore hold ``store_lock``
for each write, and readers hold it while they open a fresh view and query.
"""

import os
import time
from contextlib import contextmanager
from pathlib import Path

WINDOWS_STDIO_LIMIT = 2048  # Upper bound accepted by msvcrt._setmaxstdio.
LOCK_TIMEOUT = 600  # seconds; a write batch holds the lock for milliseconds.


def raise_windows_index_cache_limit():
    if os.name != "nt":
        return None
    import ctypes

    runtime = ctypes.windll.msvcrt
    if runtime._getmaxstdio() < WINDOWS_STDIO_LIMIT:
        runtime._setmaxstdio(WINDOWS_STDIO_LIMIT)
    return runtime._getmaxstdio()


def open_persistent_client(path, fresh=False, **kwargs):
    """fresh=True drops this process's cached view so the store is read as it is now."""
    import chromadb

    raise_windows_index_cache_limit()
    if fresh:
        from chromadb.api.client import SharedSystemClient

        SharedSystemClient.clear_system_cache()
    return chromadb.PersistentClient(path=str(Path(path)), **kwargs)


class StoreReader:
    """Warm read view of one store for a reading process. Reopening drops the HNSW indexes from
    memory (about 1.4 s to reload 130 000 vectors), so the view is reopened only when another
    process has written: every write advances Chroma's sequence ids. Use under ``store_lock``."""

    def __init__(self, path):
        self.path = Path(path)
        self._client, self._stamp = None, None

    def stamp(self):
        import sqlite3

        db = sqlite3.connect(f"file:{(self.path / 'chroma.sqlite3').as_posix()}?mode=ro", uri=True, timeout=30)
        try:
            return db.execute("""SELECT (SELECT max(seq_id) FROM embeddings_queue),
                (SELECT max(seq_id) FROM max_seq_id), (SELECT count(*) FROM collections),
                (SELECT count(*) FROM segments)""").fetchone()
        finally:
            db.close()

    def reset(self):
        self._client = None

    def client(self):
        stamp = self.stamp()
        if self._client is None or stamp != self._stamp:
            self._client = open_persistent_client(self.path, fresh=True)
            self._stamp = stamp
        return self._client


@contextmanager
def store_lock(path, timeout=LOCK_TIMEOUT):
    """Exclusive inter-process lock for one Chroma store directory."""
    target = Path(path)
    target.mkdir(parents=True, exist_ok=True)
    with open(target / ".boursamind.lock", "a+b") as handle:
        deadline = time.monotonic() + timeout
        while True:
            try:
                _lock(handle)
                break
            except OSError:
                if time.monotonic() > deadline:
                    raise TimeoutError(f"Vector store busy: {target}") from None
                time.sleep(0.05)
        try:
            yield
        finally:
            _unlock(handle)


if os.name == "nt":
    import msvcrt

    def _lock(handle):
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)

    def _unlock(handle):
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
else:
    import fcntl

    def _lock(handle):
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _unlock(handle):
        fcntl.flock(handle, fcntl.LOCK_UN)
