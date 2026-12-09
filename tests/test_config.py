"""A .env copied verbatim from .env.example leaves several values empty: they mean "default"."""

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_settings_left_empty_fall_back_to_their_defaults(tmp_path, monkeypatch):
    from app import config

    monkeypatch.setenv("OLLAMA_EMBED_URL", "")
    monkeypatch.setenv("BOURSAMIND_EMBED_BATCH", "  ")
    assert config.setting("OLLAMA_EMBED_URL", "http://127.0.0.1:11434") == "http://127.0.0.1:11434"
    assert config.setting("BOURSAMIND_EMBED_BATCH", "32") == "32"
    assert config.configured_list("BOURSAMIND_EMBED_BATCH") == []


def test_example_environment_file_loads_with_working_values(tmp_path):
    script = ("import app.config as c, app.api.keys, app.ingestion.collector_sync as s;"
              "print(c.OLLAMA_EMBED_URL, s.EMBED_BATCH, c.INTERNAL_NETWORKS)")
    environment = {line.split("=", 1)[0]: line.split("=", 1)[1].split("#")[0].strip()
                   for line in (ROOT / ".env.example").read_text(encoding="utf-8").splitlines()
                   if "=" in line and not line.lstrip().startswith("#")}
    environment.update({"PYTHONPATH": str(ROOT), "SYSTEMROOT": __import__("os").environ.get("SYSTEMROOT", "")})
    result = subprocess.run([sys.executable, "-c", script], cwd=tmp_path, env=environment,
                            capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stderr
    assert result.stdout.split()[:2] == ["http://127.0.0.1:11434", "32"]
