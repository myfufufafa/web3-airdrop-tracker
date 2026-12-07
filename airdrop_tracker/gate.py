"""Deterministic pre-commit gate for web3-airdrop-tracker.

Small rule pack in the spirit of deterministic security gates: scan the
state file's free-text fields for things that must never be committed —
seed phrases, private keys, API tokens. Pure stdlib, no network, no LLM.
A finding is a hard failure: fix the record, do not commit it.

This is a *gate*, not a guarantee: it catches common shapes, it cannot
prove a value is safe. The operator stays responsible for what they type.
"""

from __future__ import annotations

import re

from .model import Airdrop, Store

# -- rule pack: secrets ------------------------------------------------
# 12/24-word mnemonic: 12 or 24 space-separated lowercase words.
_MNEMONIC_12 = re.compile(r"\b(?:[a-z]{3,8}\s+){11}[a-z]{3,8}\b")
_MNEMONIC_24 = re.compile(r"\b(?:[a-z]{3,8}\s+){23}[a-z]{3,8}\b")
# Raw hex private key: 64 hex chars, optionally 0x-prefixed.
_HEX_KEY = re.compile(r"\b0x[0-9a-fA-F]{64}\b|\b[0-9a-fA-F]{64}\b")
# Common API token shapes.
_TOKEN = re.compile(
    r"\b(?:sk-[A-Za-z0-9]{8,}|ghp_[A-Za-z0-9]{20,}|xox[baprs]-[A-Za-z0-9-]{8,}|"
    r"AKIA[0-9A-Z]{16})\b"
)
# Explicit secret markers a human might type by accident.
_MARKER = re.compile(
    r"\b(?:seed phrase|mnemonic|private key|secret key|api[_-]?key\s*[:=])",
    re.IGNORECASE,
)

RULES = (
    ("mnemonic-12", _MNEMONIC_12, "looks like a 12-word seed phrase"),
    ("mnemonic-24", _MNEMONIC_24, "looks like a 24-word seed phrase"),
    ("hex-private-key", _HEX_KEY, "looks like a 64-hex private key"),
    ("api-token", _TOKEN, "looks like an API token"),
    ("secret-marker", _MARKER, "mentions a secret/seed/private key"),
)


def scan_text(text: str) -> list[str]:
    """Return the rule ids that match ``text`` (empty = clean)."""
    return [rule_id for rule_id, pattern, _ in RULES if pattern.search(text)]


def scan_airdrop(item: Airdrop) -> list[dict]:
    """Scan one airdrop's free-text fields. Returns findings (possibly empty)."""
    findings = []
    fields = {
        "notes": item.notes,
        "reward": item.reward,
        **{f"tasks[{i}].title": t.title for i, t in enumerate(item.tasks)},
        **{f"log[{i}].text": e.text for i, e in enumerate(item.log)},
    }
    for field_name, text in fields.items():
        for rule_id in scan_text(text or ""):
            findings.append(
                {
                    "airdrop": item.name,
                    "field": field_name,
                    "rule": rule_id,
                    "detail": next(d for r, _, d in RULES if r == rule_id),
                }
            )
    return findings


def scan_store(store: Store) -> list[dict]:
    """Scan every airdrop in the store. Empty list = gate passes."""
    findings: list[dict] = []
    for item in store.airdrops:
        findings.extend(scan_airdrop(item))
    return findings
