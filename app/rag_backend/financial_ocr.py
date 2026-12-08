"""Local OCR evidence. OCR is kept outside validated financial observations."""
import csv
from hashlib import sha256
from io import StringIO
from itertools import groupby
from pathlib import Path
import os
import shutil
import subprocess
import tempfile

LANGUAGES = "fra+eng"
DPI = 200
FALLBACK_DPI = 150
PAGE_TIMEOUT = 45
FALLBACK_TIMEOUT = 120
CACHE_VERSION = "tsv-psm6-v1"


class OCRUnavailable(RuntimeError):
    pass


class LocalOCR:
    def __init__(self, tessdata: Path, cache: Path, single_thread: bool = False):
        self.single_thread = single_thread
        executable = os.getenv("TESSERACT_EXE") or shutil.which("tesseract")
        if not executable and os.name == "nt":
            default = Path(os.getenv("ProgramFiles", r"C:\Program Files")) / "Tesseract-OCR/tesseract.exe"
            executable = str(default) if default.is_file() else None
        if not executable:
            raise OCRUnavailable("Tesseract executable unavailable. Set TESSERACT_EXE or install Tesseract.")
        configured = os.getenv("TESSDATA_PREFIX")
        directory = Path(configured) if configured else Path(tessdata)
        if not configured and not all((directory / f"{lang}.traineddata").is_file()
                                      for lang in LANGUAGES.split("+")):
            installed = Path(executable).resolve().parent / "tessdata"
            if installed.is_dir():
                directory = installed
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

    def read(self, page, digest):
        cached = self.cached(page.number + 1, digest)
        if cached is not None:
            return cached, True
        return self.recognize(page.number + 1, digest, self.render(page)), False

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

    def read_numeric_region(self, page, source_digest, rect, *, dpi=300, integer_only=False):
        """Re-read a caller-localized numeric cell, with a region-specific checkpoint."""
        import pymupdf

        rect = pymupdf.Rect(rect)
        if rect.is_empty or not page.rect.contains(rect) or abs(rect) > 12000 or not 150 <= dpi <= 400:
            raise ValueError("Numeric region exceeds the supported page or rendering bounds")
        key = sha256(f"{source_digest}:{page.number}:{self.signature}:{tuple(rect)}:{dpi}:{integer_only}:numeric-psm7-v1".encode()).hexdigest()
        path = self.cache / f"{key}.numeric"
        if path.is_file():
            return path.read_text(encoding="utf8"), True
        whitelist = "0123456789-() " if integer_only else "0123456789,.-() "
        command = self.command[:self.command.index("--psm")] + [
            "--psm", "7", "-c", f"tessedit_char_whitelist={whitelist}"]
        data = page.get_pixmap(dpi=dpi, clip=rect, alpha=False).tobytes("png")
        result = subprocess.run(command,input=data,capture_output=True,timeout=15,check=True)
        raw = result.stdout.decode("utf8").strip()
        self.cache.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=self.cache, delete=False) as stream:
            stream.write(raw.encode("utf8"))
            temporary = Path(stream.name)
        try:
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
        return raw, False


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


def primary_asset_candidates(lines, page_number):
    """Read the assets total only when heading, unit, scope and both year anchors are visible."""
    from .financial_extraction import amount, clean

    def text(words):
        return " ".join(word["text"] for word in words)

    def center(word):
        return int(word["left"]) + int(word["width"]) / 2

    header = clean(" ".join(text(line) for line in lines[:5]))
    if not all(term in header for term in ("bilan consolide actif", "en tnd")):
        return []
    year_words = next(([word for word in line if len(word["text"]) == 4 and word["text"].isdecimal()]
                       for line in lines[:12]
                       if sum(len(word["text"]) == 4 and word["text"].isdecimal() for word in line) == 2), [])
    if len(year_words) != 2:
        return []
    left_year, right_year = sorted(year_words, key=center)
    if left_year["text"] == right_year["text"]:
        return []
    width = center(right_year) - center(left_year)
    boundary = (center(left_year) + center(right_year)) / 2
    answers = []
    for line in lines:
        left = [word for word in line if center(word) < center(left_year) - width / 2]
        if clean(text(left)) != "total des actifs":
            continue
        for year, words in ((left_year["text"], [w for w in line if w not in left and center(w) < boundary]),
                            (right_year["text"], [w for w in line if center(w) >= boundary])):
            raw = text(words)
            value = amount(raw)
            if value is None:
                continue
            xs = [int(w["left"]) for w in words]
            ys = [int(w["top"]) for w in words]
            box = [min(xs), min(ys), max(x + int(w["width"]) for x, w in zip(xs, words)),
                   max(y + int(w["height"]) for y, w in zip(ys, words))]
            answers.append({"scope": "consolidated", "metric": "assets", "period": year + "-12-31",
                            "value": str(value), "raw": raw, "page": page_number,
                            "bbox_pdf_points": [round(v * 72 / DPI, 2) for v in box],
                            "provenance": "tesseract_tsv", "status": "OCR_CANDIDATE"})
    return answers
