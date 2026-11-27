#!/usr/bin/env python3
"""DataPilot Phase 1 security baseline verification script (P1-08)."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

SECRET_PATTERNS = (
    ("private-key-header", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")),
    ("openai-like-live-key", re.compile(r"\bsk-(?:proj-|live-)?[A-Za-z0-9]{20,}\b")),
    ("aws-access-key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
)

ENV_PLACEHOLDER_PREFIXES = (
    "replace-with-",
    "dev-only-",
    "minioadmin",
    "datapilot_dev_password",
)


def _git_tracked_files() -> list[Path]:
    result = subprocess.run(
        ["git", "ls-files"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    return [ROOT / line.strip() for line in result.stdout.splitlines() if line.strip()]


def check_env_not_tracked(tracked: list[Path]) -> list[str]:
    errors: list[str] = []
    for path in tracked:
        rel = path.relative_to(ROOT).as_posix()
        if rel == ".env" or rel.startswith(".env.") and rel != ".env.example":
            errors.append(f"Forbidden tracked environment file: {rel}")
    return errors


def check_env_example_placeholders() -> list[str]:
    errors: list[str] = []
    env_example = ROOT / ".env.example"
    if not env_example.exists():
        return ["Missing .env.example template"]
    sensitive_keys = {
        "JWT_SECRET_KEY",
        "LLM_API_KEY",
        "EMBEDDING_API_KEY",
        "DATASOURCE_ENCRYPTION_KEY",
    }
    for lineno, raw_line in enumerate(env_example.read_text(encoding="utf-8").splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if key in sensitive_keys and not value.startswith(ENV_PLACEHOLDER_PREFIXES):
            errors.append(f".env.example:{lineno} key {key} must use a placeholder value")
    return errors


def check_no_committed_secrets(tracked: list[Path]) -> list[str]:
    errors: list[str] = []
    for path in tracked:
        rel = path.relative_to(ROOT).as_posix()
        if rel.startswith("apps/api/tests/") or rel == "scripts/check_security_baseline.py":
            continue
        if path.suffix in {".png", ".jpg", ".jpeg", ".woff", ".woff2", ".lock"}:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        for label, pattern in SECRET_PATTERNS:
            if pattern.search(text):
                errors.append(f"Potential secret ({label}) detected in tracked file: {rel}")
    return errors


def main() -> int:
    tracked = _git_tracked_files()
    issues = []
    issues.extend(check_env_not_tracked(tracked))
    issues.extend(check_env_example_placeholders())
    issues.extend(check_no_committed_secrets(tracked))

    if issues:
        for issue in issues:
            print(f"[SECURITY BASELINE FAIL] {issue}", file=sys.stderr)
        return 1

    print(
        f"[SECURITY BASELINE OK] Checked {len(tracked)} tracked files; "
        "no tracked .env or leaked secrets found."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
