"""Resolve one existing lake for all authenticated administration readers."""
from pathlib import Path
from app.config import FINANCIAL_DB, LAKE_ROOT

ROOT = LAKE_ROOT


def resolve_lake(policy):
    explicit = policy.get("lake_root")
    if "lake_root" in policy:
        if not isinstance(explicit, str) or not Path(explicit).is_absolute():
            return None, "invalid_configuration"
        root = Path(explicit)
        status = "configured"
    else:
        database = Path(policy["database"]).resolve()
        if database != FINANCIAL_DB.resolve():
            return None, "not_configured"
        root = LAKE_ROOT
        status = "workspace_default"
    if not (root / "catalog.sqlite").is_file():
        return None, "catalog_missing"
    return root, status
