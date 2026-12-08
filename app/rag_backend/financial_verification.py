"""Conservative post-generation checks for free-form grounded answers."""
import re
import unicodedata


def _compact(value: str) -> str:
    value = unicodedata.normalize("NFKC", value).casefold()
    return re.sub(r"[\s\u00a0\u202f,]", "", value)


def verify_generated_answer(answer: str, sources: list[dict]) -> tuple[bool, list[str]]:
    """Reject fabricated PDF/page citations and unsupported numeric assertions.

    This is intentionally strict. A rejected answer is replaced by a safe
    abstention by the API rather than being silently repaired.
    """
    failures = []
    allowed = {(row["file"].casefold(), int(row["page"])) for row in sources}
    citations = re.findall(r"([\w.-]+\.pdf)\s*(?:[-,;:]|pdf page|page|p\.)*\s*(\d+)", answer, re.I)
    for filename, page in citations:
        filename = filename.strip(" \t\r\n([{").strip()
        if (filename.casefold(), int(page)) not in allowed:
            failures.append(f"invalid citation: {filename} page {page}")
    evidence = _compact(" ".join(row.get("text", "") for row in sources))
    # Ignore citation page ordinals and ordinary four-digit years. All other
    # material numbers must occur verbatim in at least one retrieved excerpt.
    without_citations = re.sub(r"(?:page|p\.)\s*\d+", "", answer, flags=re.I)
    for token in re.findall(r"(?<![\w])[-+]?\d[\d\s\u00a0\u202f,.]*%?", without_citations):
        clean = _compact(token).rstrip("%.,")
        if not clean or (len(clean) == 4 and clean.isdigit() and 1900 <= int(clean) <= 2100):
            continue
        if clean not in evidence:
            failures.append(f"unsupported number: {token.strip()}")
    return not failures, failures
