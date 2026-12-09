"""Passage chunking of extracted pages (the vector ids of the live corpus depend on it: keep
the algorithm byte-identical, or bump the pipeline version and re-embed)."""
import re


def split_page(text: str, size: int = 1100, overlap: int = 180) -> list[str]:
    text = re.sub(r'[ \t]+', ' ', text)
    text = re.sub(r'\n{3,}', '\n\n', text).strip()
    if not text:
        return []
    chunks = []
    start = 0
    while start < len(text):
        end = min(start + size, len(text))
        if end < len(text):
            boundary = max(text.rfind('\n', start + 500, end), text.rfind('. ', start + 500, end))
            if boundary > start:
                end = boundary + 1
        chunks.append(text[start:end].strip())
        if end == len(text):
            break
        start = max(start + 1, end - overlap)
    return [c for c in chunks if len(c) >= 35]
