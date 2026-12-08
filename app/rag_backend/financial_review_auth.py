"""Local-only Windows reviewer authorization with an explicit operator policy."""
import csv
import ctypes
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import subprocess
import hmac
from datetime import datetime, timezone
from hashlib import sha256

SID = re.compile(r"S-1-[0-9]+(?:-[0-9]+)+")
DIGEST = re.compile(r"[a-f0-9]{64}")


class ReviewDenied(ValueError):
    pass


@dataclass(frozen=True)
class Principal:
    sid: str
    role: str

    @property
    def subject(self):
        return self.sid


def windows_sid():
    if os.name != "nt":
        raise ReviewDenied("Review requires a Windows account")
    directory = ctypes.create_unicode_buffer(32768)
    length = ctypes.windll.kernel32.GetSystemDirectoryW(directory, len(directory))
    if not 0 < length < len(directory):
        raise ReviewDenied("Could not establish the Windows system directory")
    executable = Path(directory.value) / "whoami.exe"
    output = subprocess.check_output([str(executable), "/user", "/fo", "csv", "/nh"],
                                     text=True, errors="replace", timeout=5)
    rows = list(csv.reader(output.splitlines()))
    if len(rows) != 1 or len(rows[0]) != 2 or not SID.fullmatch(rows[0][1]):
        raise ReviewDenied("Could not establish the logged-in Windows SID")
    return rows[0][1]


def load_policy():
    if os.name != "nt":
        raise ReviewDenied("Review is disabled outside Windows")
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\BoursaMind\FinancialReview",
                            access=winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as key:
            content, kind = winreg.QueryValueEx(key, "PolicyJson")
    except FileNotFoundError as exc:
        raise ReviewDenied("Review is disabled. No local policy configured.") from exc
    if kind != winreg.REG_SZ:
        raise ReviewDenied("Invalid machine review policy value")
    try:
        policy = json.loads(content)
    except ValueError as exc:
        raise ReviewDenied("Machine review policy is not valid JSON") from exc
    return validate_windows_policy(policy)


def validate_windows_policy(policy):
    if not isinstance(policy, dict) or not isinstance(policy.get("database"), str) or not Path(policy["database"]).is_absolute():
        raise ReviewDenied("The machine policy must set an absolute database path")
    if policy.get("mode") != "windows-local":
        raise ReviewDenied("Review policy must explicitly enable Windows local review")
    roles = policy.get("roles", {})
    if not isinstance(roles, dict) or not all(SID.fullmatch(sid) and role in {"reviewer", "administrator"}
                                                for sid, role in roles.items()):
        raise ReviewDenied("Invalid local review roles")
    documents = policy.get("documents", {})
    if not isinstance(documents, dict) or not all(
        DIGEST.fullmatch(digest) and isinstance(source, dict) and
        isinstance(source.get("issuer"), str) and isinstance(source.get("path"), str) and
        Path(source["path"]).is_absolute()
        for digest, source in documents.items()
    ):
        raise ReviewDenied("Invalid local document registry")
    return policy


def authenticate(policy, required):
    sid = windows_sid()
    role = policy["roles"].get(sid)
    if role not in required:
        raise ReviewDenied("Windows account lacks the required review permission")
    return Principal(sid, role)


def load_http_policy():
    """Load the separate human-review bearer policy; absent means fail closed."""
    configured = os.getenv("BOURSAMIND_REVIEW_AUTH_FILE")
    if not configured:
        raise ReviewDenied("HTTP review is disabled. No authentication policy configured.")
    path = Path(configured)
    if not path.is_absolute() or not path.is_file():
        raise ReviewDenied("HTTP review authentication policy is unavailable")
    try:
        policy = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ReviewDenied("HTTP review authentication policy is invalid") from exc
    if (not isinstance(policy, dict) or policy.get("mode") != "bearer-sha256-v1"
            or not isinstance(policy.get("database"), str)):
        raise ReviewDenied("HTTP review authentication policy is invalid")
    if not Path(policy["database"]).is_absolute() or not isinstance(policy.get("documents"), dict):
        raise ReviewDenied("HTTP review authentication policy is invalid")
    tokens = policy.get("tokens")
    if not isinstance(tokens, dict) or not tokens:
        raise ReviewDenied("HTTP review authentication policy has no principals")
    for digest, entry in tokens.items():
        if (not DIGEST.fullmatch(digest) or not isinstance(entry, dict)
                or entry.get("role") not in {"administrator", "reviewer", "observer"}
                or not isinstance(entry.get("subject"), str) or not entry["subject"].strip()):
            raise ReviewDenied("HTTP review authentication policy has an invalid principal")
    return policy


def authenticate_bearer(policy, token, required):
    if not isinstance(token, str) or len(token) < 43 or len(token) > 512:
        raise ReviewDenied("Invalid or missing review credential")
    digest = sha256(token.encode("utf-8")).hexdigest()
    return authenticate_digest(policy, digest, required)


def authenticate_digest(policy, digest, required):
    match = next((entry for key, entry in policy["tokens"].items()
                  if hmac.compare_digest(key, digest)), None)
    if not match or match["role"] not in required:
        raise ReviewDenied("Review credential lacks the required permission")
    expires = match.get("expires_at")
    if expires is not None:
        if not isinstance(expires, str):
            raise ReviewDenied("Review credential expiry is invalid")
        try:
            expiry = datetime.fromisoformat(expires.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ReviewDenied("Review credential expiry is invalid") from exc
        if expiry.tzinfo is None or expiry <= datetime.now(timezone.utc):
            raise ReviewDenied("Review credential is expired")
    return Principal(match["subject"], match["role"])
