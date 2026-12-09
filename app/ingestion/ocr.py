"""Local Tesseract OCR (fallback extraction). OCR text feeds retrieval; it is never a
verified financial observation on its own.

Languages come from BOURSAMIND_OCR_LANGUAGES (default fra+eng; add "ara" once the Arabic
traineddata is installed). The language set is part of the OCR cache signature.
TESSDATA_PREFIX wins; otherwise the tessdata directory passed by the caller, the one next
to the Tesseract executable, then the Linux system locations are tried in that order."""
import csv
from hashlib import sha256
from io import StringIO
from itertools import groupby
from pathlib import Path
import os
import shutil
import subprocess
import tempfile

from app.config import setting

LANGUAGES = setting("BOURSAMIND_OCR_LANGUAGES", "fra+eng")
DPI = 200
FALLBACK_DPI = 150
PAGE_TIMEOUT = 45
FALLBACK_TIMEOUT = 120
CACHE_VERSION = "tsv-psm6-v1"


class OCRUnavailable(RuntimeError):
    pass


class LocalOCR:
    def __init__(self, tessdata: Path | None, cache: Path, single_thread: bool = False):
        self.single_thread = single_thread
        executable = os.getenv("TESSERACT_EXE") or shutil.which("tesseract")
        if not executable and os.name == "nt":
            default = Path(os.getenv("ProgramFiles", r"C:\Program Files")) / "Tesseract-OCR/tesseract.exe"
            executable = str(default) if default.is_file() else None
        if not executable:
            raise OCRUnavailable("Tesseract executable unavailable. Set TESSERACT_EXE or install Tesseract.")
        directory = tessdata_directory(executable, tessdata)
        missing = [lang for lang in LANGUAGES.split("+") if not (directory / f"{lang}.traineddata").is_file()]
        if missing:
            raise OCRUnavailable("Missing Tesseract language data: " + ", ".join(missing))
        self.command = [executable, "stdin", "stdout", "--tessdata-dir", str(directory),
                        "-l", LANGUAGES, "--psm", "6", "-c", "tessedit_create_tsv=1"]
        self.cache = cache
        version = subprocess.run([executable, "--version"], capture_output=True, check=True, timeout=10)
        signature = sha256(CACHE_VERSION.encode() + version.stdout + str(DPI).encode())
        for lang in LANGUAGES.split("+"):
            signature.update((directory / f"{lang}.traineddata").read_bytes())
        self.signature = signature.hexdigest()

    def _path(self, page_number, digest, dpi=DPI):
        suffix = "" if dpi == DPI else f":dpi{dpi}"
        key = sha256(f"{digest}:{page_number}:{self.signature}{suffix}".encode()).hexdigest()
        return self.cache / f"{key}.tsv"

    def cached(self, page_number, digest):
        """Cached lines for a page (content digest + page + engine signature), or None."""
        for dpi in (DPI, FALLBACK_DPI):
            try:
                return list(parse(self._path(page_number, digest, dpi).read_text(encoding="utf-8")))
            except FileNotFoundError:
                continue
        return None

    @staticmethod
    def render(page):
        """Rasterize in the caller's thread: PyMuPDF documents are not thread-safe.
        The fallback resolution is rendered up front (cheap next to recognition)."""
        return {dpi: page.get_pixmap(dpi=dpi, alpha=False).tobytes("png")
                for dpi in (DPI, FALLBACK_DPI)}

    def recognize(self, page_number, digest, images):
        """Run Tesseract (thread-safe). A page that exceeds the budget is retried once at a
        lower resolution with a longer budget before the timeout is surfaced."""
        try:
            stdout, dpi = self._tesseract(images[DPI], PAGE_TIMEOUT), DPI
        except subprocess.TimeoutExpired:
            image = images.get(FALLBACK_DPI)
            if image is None:
                raise
            stdout, dpi = self._tesseract(image, FALLBACK_TIMEOUT), FALLBACK_DPI
        parsed = list(parse(stdout.decode("utf-8")))
        path = self._path(page_number, digest, dpi)
        self.cache.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=self.cache, delete=False) as output:
            output.write(stdout)
            temp = Path(output.name)
        try:
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)
        return parsed

    def _tesseract(self, image, timeout):
        # One Tesseract thread per process: pages are parallelized by the caller,
        # and OpenMP oversubscription is slower than single-threaded pages.
        env = dict(os.environ, OMP_THREAD_LIMIT="1") if self.single_thread else None
        result = subprocess.run(self.command, input=image, capture_output=True, timeout=timeout, env=env)
        if result.returncode:
            raise OCRUnavailable(result.stderr.decode("utf-8", "replace").strip())
        return result.stdout


def tessdata_directory(executable, preferred=None):
    """First directory holding every configured language. The OCR cache signature hashes
    the traineddata bytes, not their path, so moving them keeps the cache valid."""
    configured = setting("TESSDATA_PREFIX")
    if configured:
        return Path(configured)
    candidates = [Path(preferred)] if preferred else []
    candidates.append(Path(executable).resolve().parent / "tessdata")
    for root in (Path("/usr/share/tesseract-ocr"), Path("/usr/share")):
        if root.is_dir():
            candidates += sorted(root.glob("*/tessdata"), reverse=True) + [root / "tessdata"]
    for directory in candidates:
        if all((directory / f"{lang}.traineddata").is_file() for lang in LANGUAGES.split("+")):
            return directory
    return candidates[0]


def parse(content):
    words = csv.DictReader(StringIO(content), delimiter="\t")
    if not {"level", "text", "block_num", "par_num", "line_num"} <= set(words.fieldnames or []):
        raise OCRUnavailable("Tesseract did not emit the expected TSV columns")
    lines = groupby((word for word in words if word["level"] == "5" and word["text"].strip()),
                    key=lambda word: tuple(word[x] for x in ("block_num", "par_num", "line_num")))
    for _, line in lines:
        yield list(line)


def lines_to_text(lines):
    """Render TSV words as stable, table-friendly text without inventing cells."""
    rendered = []
    for words in lines:
        ordered = sorted(words, key=lambda word: int(word["left"]))
        cells = []
        previous_right = None
        for word in ordered:
            left = int(word["left"])
            right = left + int(word["width"])
            if previous_right is not None:
                # Wide visual gaps become tabs so financial columns survive chunking.
                cells.append("\t" if left - previous_right >= 24 else " ")
            cells.append(word["text"].strip())
            previous_right = right
        line = "".join(cells).strip()
        if line:
            rendered.append(line)
    return "\n".join(rendered)
