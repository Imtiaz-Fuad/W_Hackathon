"""Shared test helpers."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Optional

ROOT = Path(__file__).resolve().parent.parent

NIGHT0_PATH = ROOT / "Night_Watch_Night_0.json"


def load_night0() -> Dict[str, Any]:
    return json.loads(NIGHT0_PATH.read_text(encoding="utf-8"))


def customer(**over) -> Dict[str, Any]:
    cust = {
        "id": "C-1",
        "segment": "SALARIED",
        "age_band": "26-35",
        "account_age_days": 400,
        "last_active_days": 1,
        "avg_monthly_out": 30000,
        "home_geo": "Dhaka",
    }
    cust.update(over)
    return cust


def counterparty(account_id: str = "B-9", first_seen=None) -> Dict[str, Any]:
    return {
        "account_id": account_id,
        "bank": "Bank X",
        "name": "Someone",
        "first_seen": first_seen,
    }


def ruleset(version: str = "T-1", rules=None, default=None) -> Dict[str, Any]:
    return {
        "version": version,
        "default": default or {"decision": "APPROVE", "reason": "NONE"},
        "rules": rules if rules is not None else [],
    }


def rule(rid: str, text: str, priority: int = 10, enabled: bool = True) -> Dict[str, Any]:
    return {"id": rid, "priority": priority, "enabled": enabled, "text": text}
