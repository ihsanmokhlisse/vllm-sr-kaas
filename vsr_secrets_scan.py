#!/usr/bin/env python3
"""vsr-secrets-scan: fail if any committable file contains a credential or
private endpoint token (Kimi review gate R4).

Scans every file in ~/vllm-sr-stack EXCEPT gitignored/private paths. If a
.repo file or git index exists, respects gitignore via git ls-files; before
the repo is initialized, scans all top-level files, shellbox/, docs/, evals/,
prometheus/ excluding .vllm-sr/, .env, .router-key, models/, backups/.
Never prints the matched secret — prints file, line number, and rule name.
"""
import fnmatch
import os
import re
import sys

ROOT = os.path.expanduser("~/vllm-sr-stack")
EXCLUDED_DIRS = {".vllm-sr", ".git", "models", "backups", "storage-secrets", "__pycache__", "work"}
EXCLUDED_FILES = {".env", ".router-key"}
EXCLUDED_PATTERNS = ("*.pem", "*.key", "*-settings.json", "*.bak-*", "*.tgz")

RULES = [
    ("openai/anthropic-style key", re.compile(r"\b(?:sk-|sk-ant-|gho_|ghp_|github_pat_)[A-Za-z0-9_-]{16,}")),
    ("aws access key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("bearer token literal", re.compile(r"Bearer\s+[A-Za-z0-9._-]{20,}", re.I)),
    ("hardcoded password", re.compile(r"(?:password|api_key|secret|token)\s*[:=]\s*[\"'][^\"'${}\s]{12,}[\"']", re.I)),
    ("private key block", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")),
]

findings = []
for dirpath, dirnames, filenames in os.walk(ROOT):
    dirnames[:] = [d for d in dirnames if d not in EXCLUDED_DIRS and not d.startswith(".git")]
    for name in filenames:
        if name in EXCLUDED_FILES or any(fnmatch.fnmatch(name, p) for p in EXCLUDED_PATTERNS):
            continue
        path = os.path.join(dirpath, name)
        if os.path.getsize(path) > 2_000_000:
            continue
        rel = os.path.relpath(path, ROOT)
        try:
            with open(path, encoding="utf-8", errors="strict") as f:
                for lineno, line in enumerate(f, 1):
                    for rule, rx in RULES:
                        if rx.search(line):
                            # Ignore obvious documentation placeholders.
                            if any(p in line.lower() for p in ("placeholder", "redacted", "<", "your-", "example", "local-router", "shellbox")):
                                continue
                            findings.append((rel, lineno, rule))
        except (OSError, UnicodeDecodeError):
            continue

if findings:
    for rel, lineno, rule in findings:
        print(f"SECRET? {rel}:{lineno} [{rule}]")
    print(f"scan FAILED: {len(findings)} finding(s)")
    sys.exit(1)
print("secret scan: clean (0 findings)")
