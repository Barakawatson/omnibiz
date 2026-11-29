"""AI Store Manager tables (spec 6.8)."""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import JSON, String
from sqlalchemy.dialects import mysql
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import ID, Base, Str16, Str40, Str60, TenantScoped


class AiConversation(TenantScoped, Base):
    __tablename__ = "ai_conversations"
    tenant_fks = {"user_id": "users"}
    user_id: Mapped[int] = mapped_column(ID)
    branch_id: Mapped[int | None] = mapped_column(ID)
    surface: Mapped[Str16] = mapped_column(default="BACKOFFICE")  # POS / BACKOFFICE
    title: Mapped[str | None]
    status: Mapped[Str16] = mapped_column(default="OPEN")


class AiMessage(TenantScoped, Base):
    __tablename__ = "ai_messages"
    tenant_fks = {"conversation_id": "ai_conversations"}
    conversation_id: Mapped[int] = mapped_column(ID)
    role: Mapped[Str16]
    content_json: Mapped[list | dict | None] = mapped_column(JSON)  # full content blocks, replayed verbatim
    model: Mapped[str | None] = mapped_column(String(60))


class AiWriteProposal(TenantScoped, Base):
    """Write tools only ever create these. A human approves; the change then runs under the human's JWT."""

    __tablename__ = "ai_write_proposals"
    tenant_fks = {"conversation_id": "ai_conversations", "decided_by": "users"}
    conversation_id: Mapped[int | None] = mapped_column(ID)
    tool_name: Mapped[Str60]
    summary: Mapped[str | None]
    payload_json: Mapped[dict | None] = mapped_column(JSON)
    required_permission: Mapped[Str40]
    status: Mapped[Str16] = mapped_column(default="PENDING")  # PENDING / APPROVED / REJECTED / EXPIRED
    decided_by: Mapped[int | None] = mapped_column(ID)
    decided_at: Mapped[datetime | None] = mapped_column(mysql.DATETIME(fsp=6))
    result_json: Mapped[dict | None] = mapped_column(JSON)


class AiToolCall(TenantScoped, Base):
    __tablename__ = "ai_tool_calls"
    tenant_fks = {"message_id": "ai_messages", "write_proposal_id": "ai_write_proposals"}
    message_id: Mapped[int | None] = mapped_column(ID)
    tool_name: Mapped[Str60]
    input_json: Mapped[dict | None] = mapped_column(JSON)
    output_summary: Mapped[str | None]
    status: Mapped[Str16] = mapped_column(default="OK")
    duration_ms: Mapped[int | None]
    write_proposal_id: Mapped[int | None] = mapped_column(ID)


class AiUsageEvent(TenantScoped, Base):
    __tablename__ = "ai_usage_events"
    tenant_fks = {"conversation_id": "ai_conversations"}
    conversation_id: Mapped[int | None] = mapped_column(ID)
    model: Mapped[Str60]
    input_tokens: Mapped[int] = mapped_column(default=0)
    output_tokens: Mapped[int] = mapped_column(default=0)
    cache_read_tokens: Mapped[int] = mapped_column(default=0)
    cache_write_tokens: Mapped[int] = mapped_column(default=0)
    credits: Mapped[int] = mapped_column(default=0)
    request_id: Mapped[str | None] = mapped_column(String(80))


__all__ = ["AiConversation", "AiMessage", "AiWriteProposal", "AiToolCall", "AiUsageEvent"]
