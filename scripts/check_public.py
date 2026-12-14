#!/usr/bin/env python3
"""Scan publishable files for secrets and personal data before publishing.

Usage: python3 scripts/check_public.py [root]

Flags likely API keys/tokens, private-key markers, password assignments
and email addresses. GitHub noreply addresses and example domains are
allowed. Findings print file and line only — never the matched value.
Exits nonzero when anything is found. Standard library only.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

_SKIP_DIRS = {".git", "__pycache__", ".venv", "venv", "data", "records",
              "dist", "build", "node_modules"}
_SKIP_SUFFIXES = {".pyc", ".png", ".jpg", ".jpeg", ".gif", ".ico", ".zip",
                  ".gz", ".pdf", ".sqlite", ".sqlite3", ".db", ".bak"}

_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("private key marker", re.compile(r"BEGIN (?:RSA |EC |OPENSSH |PGP )?PRIVATE KEY")),
    ("AWS access key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("GitHub token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b")),
    ("GitHub fine-grained token", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b")),
    ("OpenAI-style key", re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_-]{20,}\b")),
    ("Slack token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b")),
    ("bearer token", re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._-]{20,}")),
    (
        "secret assignment",
        re.compile(
            r"(?i)\b(?:api[_-]?key|access[_-]?token|auth[_-]?token|"
            r"client[_-]?secret|password|passwd)\b\s*[:=]\s*"
            r"[\"'][^\"'\s]{8,}[\"']"
        ),
    ),
]

_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@([A-Za-z0-9.-]+\.[A-Za-z]{2,})\b")
_ALLOWED_EMAIL_DOMAINS = {
    "users.noreply.github.com",
    "example.com",
    "example.org",
    "example.net",
}


def scan_file(path: Path) -> list[str]:
    """Return finding descriptions for one file (no secret values)."""
    findings: list[str] = []
    if path.name.startswith(".env"):
        findings.append(f"{path}: environment file must not be published")
        return findings
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return findings
    for line_number, line in enumerate(text.splitlines(), start=1):
        for name, pattern in _PATTERNS:
            if pattern.search(line):
                findings.append(f"{path}:{line_number}: possible {name}")
        for match in _EMAIL_RE.finditer(line):
            if match.group(1).lower() not in _ALLOWED_EMAIL_DOMAINS:
                findings.append(f"{path}:{line_number}: email address")
    return findings


def scan_tree(root: Path) -> list[str]:
    findings: list[str] = []
    for path in sorted(root.rglob("*")):
        if any(part in _SKIP_DIRS for part in path.relative_to(root).parts):
            continue
        if not path.is_file() or path.suffix.lower() in _SKIP_SUFFIXES:
            continue
        findings.extend(scan_file(path))
    return findings


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    root = Path(args[0]) if args else Path(__file__).resolve().parent.parent
    if not root.is_dir():
        print(f"check_public: {root} is not a directory", file=sys.stderr)
        return 2
    findings = scan_tree(root)
    if findings:
        print("check_public: possible secrets/personal data found:")
        for finding in findings:
            print(f"  {finding}")
        return 1
    print(f"check_public: no secrets or personal data found under {root}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
