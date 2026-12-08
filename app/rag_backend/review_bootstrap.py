"""One-time, non-destructive bootstrap for HTTP human-review credentials."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import secrets


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--policy", type=Path, required=True)
    parser.add_argument("--token-file", type=Path, required=True)
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--subject", required=True)
    parser.add_argument("--role", choices=("administrator", "reviewer", "observer"),
                        default="administrator")
    args = parser.parse_args()
    if not args.database.is_absolute() or not args.subject.strip():
        parser.error("database must be absolute and subject must be non-empty")
    token = secrets.token_urlsafe(32)
    policy = {"mode": "bearer-sha256-v1", "database": str(args.database),
              "documents": {}, "tokens": {sha256(token.encode()).hexdigest(): {
                  "subject": args.subject.strip(), "role": args.role}}}
    args.policy.parent.mkdir(parents=True, exist_ok=True)
    args.token_file.parent.mkdir(parents=True, exist_ok=True)
    with args.policy.open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(json.dumps(policy, indent=2) + "\n")
    try:
        with args.token_file.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(token + "\n")
        if os.name != "nt":
            os.chmod(args.policy, 0o600)
            os.chmod(args.token_file, 0o600)
    except BaseException:
        # Policy contains only the digest; removing it is safe if secret-file creation failed.
        args.policy.unlink(missing_ok=True)
        raise
    print(json.dumps({"created": True, "policy": str(args.policy),
                      "token_file": str(args.token_file), "role": args.role}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
