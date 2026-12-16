"""Inspect Git-indexed files without printing possible credential values."""

from pathlib import Path, PurePosixPath
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
PRIVATE_PARTS = {"data", "sessions", "logs", "backups", ".private", "private", "secrets", "keys", ".venv", "venv", "__pycache__"}
TOKEN_PATTERNS = {
    "private-key": re.compile(rb"-----BEGIN (?:[A-Z0-9]+ )?PRIVATE KEY-----"),
    "github-token": re.compile(rb"(?:gh[oprsu]_[A-Za-z0-9]{36,255}|github_pat_[A-Za-z0-9_]{50,255})"),
    "telegram-bot-token": re.compile(rb"(?<![A-Za-z0-9_])[0-9]{6,12}:[A-Za-z0-9_-]{30,50}(?![A-Za-z0-9_-])"),
    "aws-access-key": re.compile(rb"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"),
}


def git(*args):
    return subprocess.check_output(["git", "-C", str(ROOT), *args], stderr=subprocess.PIPE)


def private_path(name):
    path = PurePosixPath(name)
    base = path.name.lower()
    if any(part in PRIVATE_PARTS for part in path.parts):
        return True
    if base == ".env.example":
        return False
    return (base == ".env" or base.startswith(".env.") or base.endswith(".env")
            or ".env." in base or ".session" in base
            or re.search(r"\.(?:db|sqlite3?)(?:-|$)", base) is not None
            or path.suffix.lower() in {".pem", ".key", ".p12", ".pfx", ".log", ".bak", ".backup"}
            or ".log." in base or base.startswith(("id_rsa", "id_ed25519", "credentials", "secrets")))


def main():
    try:
        names = [name.decode("utf-8") for name in git("ls-files", "--cached", "-z").split(b"\0") if name]
    except subprocess.CalledProcessError:
        print("Repository check requires an initialized Git repository.", file=sys.stderr)
        return 2
    if not names:
        print("No indexed files to inspect.", file=sys.stderr)
        return 2
    findings = []
    for name in names:
        if private_path(name):
            findings.append(f"{name}: private/runtime file")
        content = git("show", ":" + name)
        for kind, pattern in TOKEN_PATTERNS.items():
            for match in pattern.finditer(content):
                line = content.count(b"\n", 0, match.start()) + 1
                findings.append(f"{name}:{line}: possible {kind}")
    if findings:
        print("Repository check failed; values are intentionally omitted:", file=sys.stderr)
        for finding in findings:
            print("- " + finding, file=sys.stderr)
        return 1
    print(f"Repository check passed: {len(names)} indexed files; no blocked paths or recognized credential formats.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
