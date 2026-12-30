"""Alert rules: which anomalies raise an alert, on which channels (``deploy/alerts/rules.yaml``)."""

from __future__ import annotations

from fnmatch import fnmatchcase
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field

from netsight_common.schemas import AnomalyEvent

Channel = Literal["telegram", "email"]
CHANNELS: tuple[Channel, ...] = ("telegram", "email")


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Match(_Strict):
    severities: tuple[Literal["info", "warning", "critical"], ...] = ()
    kinds: tuple[str, ...] = ()
    metrics: tuple[str, ...] = ()
    devices: tuple[str, ...] = ()
    """Shell-style patterns (``core-*``)."""

    def fits(self, event: AnomalyEvent) -> bool:
        return (
            (not self.severities or event.severity in self.severities)
            and (not self.kinds or event.kind in self.kinds)
            and (not self.metrics or event.metric in self.metrics)
            and (not self.devices or any(fnmatchcase(event.device, p) for p in self.devices))
        )


class Rule(_Strict):
    name: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,62}$")
    match: Match = Match()
    channels: tuple[Channel, ...]
    cooldown_s: float | None = Field(default=None, ge=0)


class Defaults(_Strict):
    cooldown_s: float = Field(default=900.0, ge=0)
    resolve_hold_s: float = Field(default=300.0, ge=0)


class RuleSet(_Strict):
    defaults: Defaults = Defaults()
    rules: tuple[Rule, ...] = Field(min_length=1)

    def first_match(self, event: AnomalyEvent) -> Rule | None:
        return next((r for r in self.rules if r.match.fits(event)), None)

    def cooldown_s(self, rule: Rule) -> float:
        return self.defaults.cooldown_s if rule.cooldown_s is None else rule.cooldown_s

    @classmethod
    def load(cls, path: Path) -> RuleSet:
        rules = cls.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
        names = [r.name for r in rules.rules]
        if len(names) != len(set(names)):
            msg = f"{path}: rule names must be unique"
            raise ValueError(msg)
        return rules
