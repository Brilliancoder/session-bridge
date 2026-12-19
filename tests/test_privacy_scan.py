"""Exercise the privacy scanner on isolated, synthetic working trees."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

SCANNER = Path(__file__).resolve().parents[1] / "scripts" / "privacy_scan.py"


def _scan(root: Path, text: str, *args: str) -> subprocess.CompletedProcess[str]:
    (root / "note.txt").write_text(text, encoding="utf-8")
    return subprocess.run(
        [sys.executable, str(SCANNER), "--root", str(root), *args],
        env={**os.environ, "PRIVACY_DENY_PATTERNS": ""},
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.parametrize(
    "text",
    [
        "Ordinary project notes",
        "author@" + "example.com",
        "author@" + "example.org",
        "author@" + "users.noreply.github.com",
        "noreply@" + "mail.invalid",
    ],
)
def test_clean_tree_and_allowed_emails_pass(tmp_path: Path, text: str) -> None:
    result = _scan(tmp_path, text)
    assert result.returncode == 0, result.stderr


# Assemble matches at runtime so the scanner can scan this file too.
@pytest.mark.parametrize(
    ("text", "rule"),
    [
        ("/Users/" + "alice", "macos-home-path"),
        ("/home/" + "alice", "linux-home-path"),
        ("C:\\Users\\" + "alice", "windows-home-path"),
        ("-----BEGIN " + "PRIVATE KEY-----", "private-key"),
        ("author@" + "mail.invalid", "email-address"),
    ],
)
def test_leak_reports_location_and_rule(tmp_path: Path, text: str, rule: str) -> None:
    result = _scan(tmp_path, f"Project notes\n{text}\n")
    assert result.returncode == 1, result.stdout
    assert f"note.txt:2: [{rule}]" in result.stderr


def test_deny_matches_case_insensitively(tmp_path: Path) -> None:
    result = _scan(tmp_path, "BlueBird", "--deny", "bluebird")
    assert result.returncode == 1, result.stdout
    assert "note.txt:1: [deny:bluebird]" in result.stderr
