"""SQLAlchemy models of the relational schema.

TimescaleDB specifics (hypertables, compression, retention, continuous aggregates) live
in the Alembic migrations, not here. The hot ingestion path writes with asyncpg directly
(see :mod:`netsight_backend.ingest.store`); these models serve the API and tests.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    DateTime,
    Double,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import INET, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


class Device(Base):
    __tablename__ = "devices"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(Text, unique=True)
    address: Mapped[str | None] = mapped_column(Text)
    sys_name: Mapped[str | None] = mapped_column(Text)
    sys_descr: Mapped[str | None] = mapped_column(Text)
    agent: Mapped[str | None] = mapped_column(Text)
    first_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    interfaces: Mapped[list[Interface]] = relationship(
        back_populates="device", cascade="all, delete-orphan", order_by="Interface.if_index"
    )


class Interface(Base):
    __tablename__ = "interfaces"
    __table_args__ = (UniqueConstraint("device_id", "name", name="uq_interface_name"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    device_id: Mapped[int] = mapped_column(ForeignKey("devices.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(Text)
    if_index: Mapped[int | None] = mapped_column(Integer)
    description: Mapped[str | None] = mapped_column(Text)
    speed_bps: Mapped[int | None] = mapped_column(BigInteger)

    device: Mapped[Device] = relationship(back_populates="interfaces")


class Series(Base):
    """One time series: a metric of a device, optionally of one of its interfaces."""

    __tablename__ = "series"
    __table_args__ = (
        UniqueConstraint(
            "device_id",
            "interface_id",
            "metric",
            name="uq_series_key",
            postgresql_nulls_not_distinct=True,
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    device_id: Mapped[int] = mapped_column(ForeignKey("devices.id", ondelete="CASCADE"))
    interface_id: Mapped[int | None] = mapped_column(
        ForeignKey("interfaces.id", ondelete="CASCADE")
    )
    metric: Mapped[str] = mapped_column(Text)


class Sample(Base):
    """Hypertable partitioned by ``ts``; the ``(series_id, ts)`` key makes writes idempotent."""

    __tablename__ = "samples"

    series_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    value: Mapped[float] = mapped_column(Double)


class SyslogEvent(Base):
    __tablename__ = "syslog_events"
    __table_args__ = (Index("ix_syslog_device_ts", "device_id", text("ts DESC")),)

    event_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    device_id: Mapped[int | None] = mapped_column(
        ForeignKey("devices.id", ondelete="SET NULL"), nullable=True
    )
    agent: Mapped[str] = mapped_column(Text)
    source_ip: Mapped[str] = mapped_column(INET)
    facility: Mapped[int | None] = mapped_column(SmallInteger)
    severity: Mapped[int | None] = mapped_column(SmallInteger)
    hostname: Mapped[str | None] = mapped_column(Text)
    app: Mapped[str | None] = mapped_column(Text)
    message: Mapped[str] = mapped_column(Text)
