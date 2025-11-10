from sqlalchemy import Column, Integer, String, DateTime, Text, Enum, JSON, ForeignKey, Index, Boolean
from sqlalchemy.orm import relationship, Mapped, mapped_column
from datetime import datetime
from typing import Optional
from enum import Enum as PyEnum
from db import Base  # type: ignore  # noqa: E402


class CallStatus(str, PyEnum):
    scheduled = "scheduled"
    queued = "queued"
    initiated = "initiated"
    ringing = "ringing"
    connected = "connected"
    completed = "completed"
    failed = "failed"
    canceled = "canceled"


class ScheduledCall(Base):
    __tablename__ = "scheduled_calls"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    phone_number: Mapped[str] = mapped_column(String(32), index=True, nullable=False)
    schedule_time: Mapped[datetime] = mapped_column(DateTime, index=True, nullable=False)
    status: Mapped[str] = mapped_column(String(20), index=True, default=CallStatus.scheduled.value)
    metadata_json: Mapped[Optional[dict]] = mapped_column("metadata", JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)

    # External Call API linkage
    external_call_id: Mapped[Optional[str]] = mapped_column(String(64), index=True, nullable=True)
    external_last_status: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)

    # Retry info
    retry_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    max_retries: Mapped[int] = mapped_column(Integer, default=3, nullable=False)
    last_attempt_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    next_retry_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    auto_retry_enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    # Cancellation reason or failure reason
    reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    def to_dict(self):
        return {
            "id": self.id,
            "phone_number": self.phone_number,
            "schedule_time": self.schedule_time.isoformat(),
            "status": self.status,
            "metadata": self.metadata_json,
            "created_at": self.created_at.isoformat(),
            "updated_at": self.updated_at.isoformat(),
            "external_call_id": self.external_call_id,
            "external_last_status": self.external_last_status,
            "retry_count": self.retry_count,
            "max_retries": self.max_retries,
            "last_attempt_at": self.last_attempt_at.isoformat() if self.last_attempt_at else None,
            "next_retry_at": self.next_retry_at.isoformat() if self.next_retry_at else None,
            "auto_retry_enabled": self.auto_retry_enabled,
            "reason": self.reason,
        }


class AuditLog(Base):
    __tablename__ = "audit_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    actor: Mapped[str] = mapped_column(String(64), nullable=False)
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    target_table: Mapped[str] = mapped_column(String(64), nullable=False)
    target_id: Mapped[str] = mapped_column(String(64), nullable=False)
    before: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    after: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, nullable=False)

    __table_args__ = (
        Index("idx_audit_target", "target_table", "target_id"),
    )


class Config(Base):
    __tablename__ = "config"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # Throttling config
    per_minute_limit: Mapped[int] = mapped_column(Integer, default=30, nullable=False)
    per_hour_limit: Mapped[int] = mapped_column(Integer, default=500, nullable=False)

    # Retry policy
    min_retry_delay_seconds: Mapped[int] = mapped_column(Integer, default=60, nullable=False)
    retry_window_minutes: Mapped[int] = mapped_column(Integer, default=60, nullable=False)
    retry_allowed_start_hour: Mapped[int] = mapped_column(Integer, default=8, nullable=False)
    retry_allowed_end_hour: Mapped[int] = mapped_column(Integer, default=20, nullable=False)

    # Downstream polling
    poll_interval_seconds: Mapped[int] = mapped_column(Integer, default=2, nullable=False)

    def to_dict(self):
        return {
            "per_minute_limit": self.per_minute_limit,
            "per_hour_limit": self.per_hour_limit,
            "min_retry_delay_seconds": self.min_retry_delay_seconds,
            "retry_window_minutes": self.retry_window_minutes,
            "poll_interval_seconds": self.poll_interval_seconds,
            "retry_allowed_start_hour": self.retry_allowed_start_hour,
            "retry_allowed_end_hour": self.retry_allowed_end_hour,
        }


