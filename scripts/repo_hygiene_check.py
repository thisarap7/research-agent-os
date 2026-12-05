#!/usr/bin/env python3
"""Automated repository hygiene gate: fail on secrets, private IPs, SSH keys, or personal PII.

Usage:
    python scripts/repo_hygiene_check.py
"""
from __future__ import annotations

import ipaddress
from pathlib import Path
import re
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]
SKIP_DIRS = {".git", "__pycache__", ".pytest_cache", ".venv", "venv", "dist", "build"}
SELF_REL = "scripts/repo_hygiene_check.py"

# Explicit, narrow allowlist ONLY for synthetic leak-guard test fixtures.
ALLOWED_FIXTURE_KEYS = {
    "tests/agent_handoff/test_handoff_bus.py": {"sk-proj-1234567890abcdef"},
    "tests/agent_handoff/test_unified_memory.py": {"sk-1234567890abcdef"},
    "tests/agent_handoff/test_vault_bridge.py": {"sk-live-1234567890abcdef"},
}

SECRET_PATTERNS = {
    "api_key": re.compile(
        r"(sk-[A-Za-z0-9\-_]{16,}|AIza[0-9A-Za-z\-_]{20,}|ghp_[A-Za-z0-9]{20,}"
        r"|github_pat_[A-Za-z0-9_]{20,}|xox[baprs]-[A-Za-z0-9\-]{10,}|gsk_[A-Za-z0-9]{20,}|hf_[A-Za-z0-9]{20,})"
    ),
    "telegram_bot_token": re.compile(r"\b\d{8,11}:[A-Za-z0-9_-]{30,}\b"),
    "private_key": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    "ssh_public_key": re.compile(r"\bssh-(?:ed25519|rsa|ecdsa)\s+[A-Za-z0-9+/=]{20,}"),
}

IPV4_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
CGNAT_NET = ipaddress.ip_network("100.64.0.0/10")
RFC1918_10 = ipaddress.ip_network("10.0.0.0/8")
RFC1918_192 = ipaddress.ip_network("192.168.0.0/16")

PERSONAL_MARKERS_RE = re.compile(
    r"(?:"
    + "|".join(
        [
            r"Users[/\\]+thisa\b",
            r"/home/thisara\b",
            r"\bthisara\b",
            r"\bthisarap7\b",
            r"gmail\.com",
            r"certniid\.org",
            r"naransmp\.net",
            r"\b7390260883\b",
            r"\b1408503344669921351\b",
            r"\b1321854700563206227\b",
            r"\bthispbot\b",
            r"\bHEART-UoM\b",
            r"\bnaransmp\b",
            r"\bMahaoya\b",
            r"\bNIID\b",
            r"\bWHOCC\b",
            r"\bredmi-15\b",
        ]
    )
    + r")",
    re.I,
)


def is_forbidden_ip(candidate: str) -> bool:
    try:
        ip = ipaddress.ip_address(candidate)
    except ValueError:
        return False
    return ip in CGNAT_NET or ip in RFC1918_10 or ip in RFC1918_192


def scan_file(path: Path, rel: str) -> list[str]:
    try:
        raw = path.read_bytes()
    except OSError as exc:
        return [f"{rel}: unreadable ({exc})"]
    if b"\x00" in raw[:4096]:
        return []

    text = raw.decode("utf-8", errors="replace")
    findings: list[str] = []
    allowed_keys = ALLOWED_FIXTURE_KEYS.get(rel, set())

    for lineno, line in enumerate(text.splitlines(), 1):
        for label, pattern in SECRET_PATTERNS.items():
            for match in pattern.finditer(line):
                val = match.group(0)
                if label == "api_key" and val in allowed_keys:
                    continue
                findings.append(f"{rel}:{lineno}: [{label}] {val[:32]}...")

        for match in IPV4_RE.finditer(line):
            ip_str = match.group(0)
            if is_forbidden_ip(ip_str):
                findings.append(f"{rel}:{lineno}: [private_or_tailnet_ip] {ip_str}")

        m = PERSONAL_MARKERS_RE.search(line)
        if m:
            findings.append(f"{rel}:{lineno}: [personal_or_org_marker] {m.group(0)}")

    return findings


def main() -> int:
    violations: list[str] = []
    files_scanned = 0

    for path in sorted(REPO_ROOT.rglob("*")):
        if not path.is_file():
            continue
        if any(part in SKIP_DIRS for part in path.parts):
            continue
        rel = path.relative_to(REPO_ROOT).as_posix()
        if rel == SELF_REL:
            continue
        files_scanned += 1
        violations.extend(scan_file(path, rel))

    if violations:
        print(f"HYGIENE CHECK FAILED: {len(violations)} violation(s) across {files_scanned} files:", file=sys.stderr)
        for v in violations:
            print(f"  - {v}", file=sys.stderr)
        return 1

    print(f"HYGIENE CHECK PASSED: 0 violations across {files_scanned} files.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
