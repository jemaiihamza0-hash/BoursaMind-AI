import json, sys, httpx, pymupdf
key = next(l.split("=",1)[1] for l in open(sys.argv[2]).read().splitlines() if l.startswith("READER_API_KEY="))
c = httpx.Client(base_url=sys.argv[1], headers={"X-API-Key": key}, timeout=120)
for meta in c.get("/api/documents", params={"limit": 200}).json()["items"]:
    if meta["kind"] != "pdf": continue
    p = f"/api/documents/{meta['id']}"
    r = c.get(p + "/text", params={"version_id": meta["version_id"]})
    if r.status_code != 200: print(meta["title"], "text", r.status_code); continue
    data = r.json(); pages = data["pages"]
    raw = c.get(p + "/file", params={"version_id": meta["version_id"]}).content
    with pymupdf.open(stream=raw, filetype="pdf") as pdf: n = len(pdf)
    checks = {
      "ids": data["document_id"] == meta["id"] and data["version_id"] == meta["version_id"],
      "status": data["status"] in ("done", "ocr_review"),
      "join": data["text"] == "\n\n".join(x["text"] for x in pages),
      "nonblank": not all(not x["text"].strip() for x in pages),
      "numbers": [x.get("page") for x in pages] == list(range(1, n + 1)),
    }
    print(meta["title"], meta.get("extraction_status"), len(pages), n, {k: v for k, v in checks.items() if not v} or "OK")
