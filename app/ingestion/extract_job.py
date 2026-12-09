"""Isolated local extraction: one child process per document, with a global deadline.

The synchronization worker never runs PyMuPDF or Tesseract in its own process for Collector
documents. A document that hangs or crashes the extractor is killed (with its whole process
tree, Tesseract included) and isolated, instead of blocking the pipeline.

Child protocol: ``python -m app.ingestion.extract_job <workdir>`` reads ``workdir/job.json``
and ``workdir/original``, and writes ``workdir/result.json`` as one of
``{"pages": [...]}``, ``{"quarantine": [reason, detail]}``.
"""

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory

from app.config import PROJECT_ROOT


class ExtractionIsolated(Exception):
    """The child failed in a way that isolates the document: args (reason, detail)."""


def run_isolated(kind, raw, *, ocr_cache=None, workers=1, only_pages=None, timeout=900):
    with TemporaryDirectory() as directory:
        work = Path(directory)
        (work / "original").write_bytes(raw)
        (work / "job.json").write_text(json.dumps({
            "kind": kind, "ocr_cache": str(ocr_cache) if ocr_cache else None, "workers": workers,
            "only_pages": sorted(only_pages) if only_pages else None}), encoding="utf-8")
        started = time.perf_counter()
        options = ({"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt"
                   else {"start_new_session": True})
        child = subprocess.Popen([sys.executable, "-m", "app.ingestion.extract_job", str(work)],
                                 cwd=str(PROJECT_ROOT), stdout=subprocess.DEVNULL,
                                 stderr=subprocess.PIPE, **options)
        try:
            _, stderr = child.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            kill_tree(child)
            raise ExtractionIsolated("extraction_timeout", {"seconds": timeout}) from None
        except BaseException:  # worker stopping (SIGTERM, Ctrl+C): never leave an orphan
            kill_tree(child)
            raise
        seconds = round(time.perf_counter() - started, 2)
        try:
            result = json.loads((work / "result.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise ExtractionIsolated("extraction_crashed", {
                "exit_code": child.returncode, "seconds": seconds,
                "stderr": stderr.decode("utf-8", "replace")[-300:]}) from None
    if "quarantine" in result:
        reason, detail = result["quarantine"]
        raise ExtractionIsolated(reason, {**(detail or {}), "seconds": seconds})
    return result["pages"]


def kill_tree(child):
    """Terminate the child and every process it started (Tesseract workers)."""
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(child.pid), "/T", "/F"],
                       capture_output=True, timeout=60)
    else:
        import signal

        try:
            os.killpg(child.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    try:
        child.wait(timeout=30)
    except subprocess.TimeoutExpired:
        child.kill()


def main(workdir):
    from app.ingestion import collector_sync
    from app.ingestion.ocr import OCRUnavailable

    work = Path(workdir)
    job = json.loads((work / "job.json").read_text(encoding="utf-8"))
    raw = (work / "original").read_bytes()
    try:
        if job["only_pages"] is not None:
            pages = collector_sync.pdf_pages(raw, job["ocr_cache"], job["workers"], set(job["only_pages"]))
        else:
            pages = collector_sync.extract(job["kind"], raw, job["ocr_cache"], job["workers"])
        result = {"pages": pages}
    except collector_sync.Quarantine as exc:
        result = {"quarantine": [exc.args[0], exc.args[1] if len(exc.args) > 1 else None]}
    except subprocess.TimeoutExpired as exc:
        result = {"quarantine": ["ocr_timeout", {"timeout": exc.timeout}]}
    except OCRUnavailable as exc:
        result = {"quarantine": ["ocr_failed", {"message": str(exc)[:200]}]}
    except Exception as exc:  # deterministic local failure of this original
        result = {"quarantine": ["extraction_failed", {"error": type(exc).__name__,
                                                       "message": str(exc)[:200]}]}
    temporary = work / "result.tmp"
    temporary.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    os.replace(temporary, work / "result.json")


if __name__ == "__main__":
    main(sys.argv[1])
