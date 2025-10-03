# database.py
from __future__ import annotations
import os
from datetime import datetime
from typing import Optional
from sqlalchemy import create_engine, String, DateTime, Boolean, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker
from sqlalchemy.dialects.sqlite import JSON as SQLITE_JSON

DB_URL = os.getenv("DATABASE_URL", "sqlite:///./app.db")

engine = create_engine(
    DB_URL,
    connect_args={"check_same_thread": False} if DB_URL.startswith("sqlite") else {},
    pool_pre_ping=True,
)

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

class Base(DeclarativeBase):
    pass

class ConversationLog(Base):
    __tablename__ = "conversation_logs"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(128), index=True)
    step: Mapped[Optional[str]] = mapped_column(String(64))
    message_content: Mapped[Optional[str]] = mapped_column(Text)
    response_content: Mapped[Optional[str]] = mapped_column(Text)
    meta: Mapped[Optional[dict]] = mapped_column(SQLITE_JSON)
    needs_human: Mapped[bool] = mapped_column(Boolean, default=False)
    auto_mode: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

def init_db():
    Base.metadata.create_all(bind=engine)
