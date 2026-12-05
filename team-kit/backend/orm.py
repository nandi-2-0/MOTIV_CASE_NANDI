"""SQLAlchemy-модели. Сейчас только история обращений (PostgreSQL)."""

from __future__ import annotations

from sqlalchemy import Float, Index, String, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class AppealRow(Base):
    __tablename__ = "appeals"
    __table_args__ = (
        Index("appeals_msisdn_updated", "msisdn", "updated_at"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    msisdn: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    created_at: Mapped[str] = mapped_column(String(40), nullable=False)
    updated_at: Mapped[str] = mapped_column(String(40), nullable=False)
    touched_at: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    intents: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    decision: Mapped[str | None] = mapped_column(String(64), nullable=True)
    ticket_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    model_calls: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    messages: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
