"""Alert rules: matching, order, validation, and the shipped defaults."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import ValidationError

from netsight_backend.alerts.rules import Match, Rule, RuleSet
from netsight_common.schemas import AnomalyEvent

RULES_FILE = Path(__file__).resolve().parents[2] / "deploy" / "alerts" / "rules.yaml"
T = datetime(2026, 12, 20, tzinfo=UTC)


def _event(
    metric: str = "if_in_bps",
    kind: str = "above_normal",
    severity: str = "warning",
    device: str = "core-rtr-01",
) -> AnomalyEvent:
    return AnomalyEvent.model_validate(
        {
            "event": "opened",
            "anomaly_id": 1,
            "device": device,
            "interface": "Te0/0/1" if metric.startswith("if_") else None,
            "metric": metric,
            "kind": kind,
            "severity": severity,
            "score": 6.0,
            "value": 2.0,
            "expected": 1.0,
            "started_at": T,
            "detected_at": T,
            "sample_ingested_at": T,
            "summary": "x",
        }
    )


def test_match_fields_are_anded_and_empty_matches_all() -> None:
    assert Match().fits(_event())
    m = Match(severities=("critical",), devices=("core-*",))
    assert m.fits(_event(severity="critical"))
    assert not m.fits(_event(severity="warning"))
    assert not m.fits(_event(severity="critical", device="edge-sw-01"))


def test_first_matching_rule_wins() -> None:
    rules = RuleSet(
        rules=(
            Rule(name="silencio", match=Match(metrics=("cpu_pct",)), channels=()),
            Rule(name="todo", channels=("email",)),
        )
    )
    first = rules.first_match(_event(metric="cpu_pct"))
    assert first is not None
    assert first.name == "silencio"
    other = rules.first_match(_event())
    assert other is not None
    assert other.name == "todo"


def test_no_matching_rule_means_no_alert() -> None:
    rules = RuleSet(
        rules=(
            Rule(name="solo-criticas", match=Match(severities=("critical",)), channels=("email",)),
        )
    )
    assert rules.first_match(_event(severity="warning")) is None


def test_cooldown_falls_back_to_defaults() -> None:
    rules = RuleSet.model_validate(
        {
            "defaults": {"cooldown_s": 60},
            "rules": [
                {"name": "a", "channels": ["email"]},
                {"name": "b", "channels": ["email"], "cooldown_s": 5},
            ],
        }
    )
    assert rules.cooldown_s(rules.rules[0]) == 60
    assert rules.cooldown_s(rules.rules[1]) == 5


@pytest.mark.parametrize(
    "bad",
    [
        {"rules": []},
        {"rules": [{"name": "a", "channels": ["sms"]}]},
        {"rules": [{"name": "Con Espacios", "channels": []}]},
        {"rules": [{"name": "a", "channels": [], "match": {"severity": ["critical"]}}]},
        {"rules": [{"name": "a", "channels": [], "cooldown_s": -1}]},
    ],
)
def test_invalid_rules_are_rejected(bad: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        RuleSet.model_validate(bad)


def test_duplicate_names_are_rejected(tmp_path: Path) -> None:
    path = tmp_path / "rules.yaml"
    path.write_text("rules:\n  - {name: a, channels: []}\n  - {name: a, channels: [email]}\n")
    with pytest.raises(ValueError, match="unique"):
        RuleSet.load(path)


def test_shipped_rules() -> None:
    rules = RuleSet.load(RULES_FILE)
    assert rules.defaults.cooldown_s == 900
    assert rules.defaults.resolve_hold_s == 300

    def channels(**kw: str) -> tuple[str, ...] | None:
        rule = rules.first_match(_event(**kw))
        return None if rule is None else rule.channels

    assert channels(metric="if_oper_up", kind="link_state", severity="critical") == (
        "telegram",
        "email",
    )
    assert channels(severity="warning") == ("email",)
    assert channels(severity="info") is None
    # Lower latency or loss than usual is good news: no alert even when "critical".
    assert channels(metric="probe_rtt_ms", kind="below_normal", severity="critical") == ()
    # Lower traffic than usual can be an outage: it still alerts.
    assert channels(metric="if_in_bps", kind="below_normal", severity="warning") == ("email",)
