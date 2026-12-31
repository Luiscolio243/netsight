"""How much broker memory each topic may use (ADR-0001)."""

from __future__ import annotations

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from netsight_common.schemas import Topic

_MIB = 1024 * 1024


class StreamBudgets(BaseSettings):
    """Memory per stream in MiB, from ``NETSIGHT_BUS_BUDGET_*`` environment variables.

    A budget in bytes holds for any fleet: a message carries one poll of one device, so
    its size grows with the number of interfaces (1.4 kB on average in the simulated
    fleet, 33 kB for a 48-port switch).

    Keep the sum, with one ``other_mb`` per topic for its dead letters, at or below 75% of
    Redis ``maxmemory``. Redis reports up to 13% less for a stream than it really uses, and
    the rest is for consumer groups and client buffers.
    """

    model_config = SettingsConfigDict(env_prefix="NETSIGHT_BUS_BUDGET_", extra="ignore")

    metrics_mb: int = Field(default=320, ge=1)
    syslog_mb: int = Field(default=32, ge=1)
    inventory_mb: int = Field(default=8, ge=1)
    anomalies_mb: int = Field(default=8, ge=1)
    other_mb: int = Field(default=4, ge=1)
    """Each dead-letter topic, and any topic without a budget of its own."""

    def bytes_for(self, topic: str) -> int:
        budgets: dict[str, int] = {
            Topic.METRICS: self.metrics_mb,
            Topic.SYSLOG: self.syslog_mb,
            Topic.INVENTORY: self.inventory_mb,
            Topic.ANOMALIES: self.anomalies_mb,
        }
        return budgets.get(topic, self.other_mb) * _MIB

    def total_bytes(self) -> int:
        """Every topic and its dead letters at their limit."""
        return sum(self.bytes_for(topic) + self.other_mb * _MIB for topic in Topic)
