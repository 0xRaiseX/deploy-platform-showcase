from datetime import datetime
from typing import Any
from sqlalchemy import String, ForeignKey, Text, DateTime, JSON, func
from sqlalchemy.orm import Mapped, mapped_column, relationship
from .base import Base


class Deployment(Base):
    __tablename__ = "deployments"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    # For monorepo: which specific service this deployment is for; None = single-service project
    service_id: Mapped[int | None] = mapped_column(
        ForeignKey("project_services.id", ondelete="SET NULL"), nullable=True
    )
    commit_sha: Mapped[str] = mapped_column(String(40), nullable=False)
    # For webhook diff builds: SHA before this push (to compute changed files)
    before_sha: Mapped[str | None] = mapped_column(String(40), nullable=True)
    status: Mapped[str] = mapped_column(String(30), default="pending", nullable=False)
    # pending | queued | building | build_timeout | deploying | running | failed | skipped
    logs: Mapped[str | None] = mapped_column(Text, nullable=True)
    pod_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    url: Mapped[str | None] = mapped_column(String(255), nullable=True)
    pipeline_steps: Mapped[list[Any] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), onupdate=func.now(), nullable=True
    )

    project: Mapped["Project"] = relationship(back_populates="deployments")
    ai_hints: Mapped[list["AIHint"]] = relationship(
        back_populates="deployment", cascade="all, delete-orphan"
    )

    def __repr__(self) -> str:
        return f"<Deployment id={self.id} status={self.status!r} sha={self.commit_sha[:7]}>"
