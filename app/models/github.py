from datetime import datetime, timezone
from typing import Any, List, Optional

from sqlalchemy import DateTime, ForeignKey, Index, Integer, JSON, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


class Repository(Base):
    __tablename__ = "repositories"
    __table_args__ = (UniqueConstraint("owner", "name", name="uq_github_repository_owner_name"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True, index=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False, index=True)
    owner: Mapped[str] = mapped_column(String(120), nullable=False, index=True)
    url: Mapped[str] = mapped_column(String(500), nullable=False)
    default_branch: Mapped[str] = mapped_column(String(255), nullable=False)
    provider: Mapped[str] = mapped_column(String(30), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        nullable=False,
    )

    pull_requests: Mapped[List["PullRequest"]] = relationship(
        "PullRequest", back_populates="repository", cascade="all, delete-orphan"
    )
    commits: Mapped[List["GitHubCommit"]] = relationship(
        "GitHubCommit", back_populates="repository", cascade="all, delete-orphan"
    )
    analysis_tasks: Mapped[List["GitHubAnalysisTask"]] = relationship(
        "GitHubAnalysisTask", back_populates="repository", cascade="all, delete-orphan"
    )

    @property
    def full_name(self) -> str:
        return f"{self.owner}/{self.name}"


class PullRequest(Base):
    __tablename__ = "pull_requests"
    __table_args__ = (
        UniqueConstraint("repository_id", "pr_number", name="uq_github_pull_request_number"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    repository_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("repositories.id", ondelete="CASCADE"), nullable=False, index=True
    )
    pr_number: Mapped[int] = mapped_column(Integer, nullable=False)
    title: Mapped[str] = mapped_column(String(500), nullable=False)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    author: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    status: Mapped[str] = mapped_column(String(30), nullable=False, index=True)
    base_branch: Mapped[str] = mapped_column(String(255), nullable=False)
    head_branch: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    merged_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    diff: Mapped[str] = mapped_column(Text, nullable=False, default="")

    repository: Mapped["Repository"] = relationship("Repository", back_populates="pull_requests")
    file_changes: Mapped[List["FileChange"]] = relationship(
        "FileChange", back_populates="pull_request", cascade="all, delete-orphan"
    )
    commits: Mapped[List["GitHubCommit"]] = relationship(
        "GitHubCommit", secondary="pull_request_commits", back_populates="pull_requests"
    )
    analysis_jobs: Mapped[List["GitHubAnalysisJob"]] = relationship(
        "GitHubAnalysisJob", back_populates="pull_request", cascade="all, delete-orphan"
    )


class GitHubCommit(Base):
    __tablename__ = "github_commits"
    __table_args__ = (UniqueConstraint("repository_id", "commit_sha", name="uq_github_commit_sha"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    repository_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("repositories.id", ondelete="CASCADE"), nullable=False, index=True
    )
    commit_sha: Mapped[str] = mapped_column(String(40), nullable=False)
    author: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    repository: Mapped["Repository"] = relationship("Repository", back_populates="commits")
    pull_requests: Mapped[List["PullRequest"]] = relationship(
        "PullRequest", secondary="pull_request_commits", back_populates="commits"
    )


class FileChange(Base):
    __tablename__ = "file_changes"
    __table_args__ = (
        UniqueConstraint("pull_request_id", "file_path", name="uq_github_file_change_path"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    pull_request_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("pull_requests.id", ondelete="CASCADE"), nullable=False, index=True
    )
    file_path: Mapped[str] = mapped_column(String(1000), nullable=False)
    previous_filename: Mapped[Optional[str]] = mapped_column(String(1000), nullable=True)
    change_type: Mapped[str] = mapped_column(String(30), nullable=False)
    lines_added: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    lines_deleted: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    patch: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    pull_request: Mapped["PullRequest"] = relationship("PullRequest", back_populates="file_changes")


class GitHubAnalysisJob(Base):
    __tablename__ = "github_analysis_jobs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    pull_request_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("pull_requests.id", ondelete="CASCADE"), nullable=False, index=True
    )
    status: Mapped[str] = mapped_column(String(40), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        nullable=False,
    )

    pull_request: Mapped["PullRequest"] = relationship("PullRequest", back_populates="analysis_jobs")


class GitHubAnalysisTask(Base):
    __tablename__ = "github_analysis_tasks"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    repository_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("repositories.id", ondelete="CASCADE"), nullable=False, index=True
    )
    pr_number: Mapped[int] = mapped_column(Integer, nullable=False)
    analysis_job_id: Mapped[Optional[str]] = mapped_column(
        String(36), ForeignKey("github_analysis_jobs.id", ondelete="SET NULL"), nullable=True
    )
    status: Mapped[str] = mapped_column(String(40), nullable=False, index=True, default="QUEUED")
    current_stage: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    progress: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    warnings: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    errors: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    metrics: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    worker_id: Mapped[Optional[str]] = mapped_column(String(100), nullable=True, index=True)
    lease_expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        nullable=False,
        index=True,
    )
    started_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    repository: Mapped["Repository"] = relationship("Repository", back_populates="analysis_tasks")
    stages: Mapped[List["GitHubAnalysisStage"]] = relationship(
        "GitHubAnalysisStage", back_populates="task", cascade="all, delete-orphan",
        order_by="GitHubAnalysisStage.id",
    )


class GitHubAnalysisStage(Base):
    __tablename__ = "github_analysis_stages"
    __table_args__ = (
        UniqueConstraint("task_id", "stage_key", name="uq_github_analysis_stage_key"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    task_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("github_analysis_tasks.id", ondelete="CASCADE"), nullable=False, index=True
    )
    stage_key: Mapped[str] = mapped_column(String(50), nullable=False)
    status: Mapped[str] = mapped_column(String(30), nullable=False)
    progress: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    result: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON, nullable=True)
    warnings: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    errors: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    metrics: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False
    )
    started_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    task: Mapped["GitHubAnalysisTask"] = relationship("GitHubAnalysisTask", back_populates="stages")


class GitHubDependencyGraphNode(Base):
    __tablename__ = "github_dependency_graph_nodes"
    __table_args__ = (
        UniqueConstraint(
            "task_id", "snapshot", "node_id",
            name="uq_github_dependency_node_snapshot",
        ),
        Index("ix_github_dependency_nodes_task_snapshot", "task_id", "snapshot"),
        Index("ix_github_dependency_nodes_file_path", "task_id", "file_path"),
        Index("ix_github_dependency_nodes_type", "task_id", "snapshot", "node_type"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    task_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("github_analysis_tasks.id", ondelete="CASCADE"), nullable=False
    )
    snapshot: Mapped[str] = mapped_column(String(10), nullable=False)
    node_id: Mapped[str] = mapped_column(String(2000), nullable=False)
    node_type: Mapped[str] = mapped_column(String(30), nullable=False)
    name: Mapped[str] = mapped_column(String(1000), nullable=False)
    file_path: Mapped[Optional[str]] = mapped_column(String(1000), nullable=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)


class GitHubDependencyGraphEdge(Base):
    __tablename__ = "github_dependency_graph_edges"
    __table_args__ = (
        UniqueConstraint(
            "task_id", "snapshot", "edge_id",
            name="uq_github_dependency_edge_snapshot",
        ),
        Index("ix_github_dependency_edges_source", "task_id", "snapshot", "source_id"),
        Index("ix_github_dependency_edges_target", "task_id", "snapshot", "target_id"),
        Index("ix_github_dependency_edges_lookup", "task_id", "edge_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    task_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("github_analysis_tasks.id", ondelete="CASCADE"), nullable=False
    )
    snapshot: Mapped[str] = mapped_column(String(10), nullable=False)
    edge_id: Mapped[str] = mapped_column(String(2500), nullable=False)
    source_id: Mapped[str] = mapped_column(String(2000), nullable=False)
    target_id: Mapped[str] = mapped_column(String(2000), nullable=False)
    relationship_type: Mapped[str] = mapped_column(String(40), nullable=False)
    confidence: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)


class GitHubDependencyImpactMetric(Base):
    __tablename__ = "github_dependency_impact_metrics"
    __table_args__ = (
        UniqueConstraint(
            "task_id", "snapshot", "symbol_id",
            name="uq_github_dependency_impact_snapshot",
        ),
        Index("ix_github_dependency_impacts_snapshot", "task_id", "snapshot"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    task_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("github_analysis_tasks.id", ondelete="CASCADE"), nullable=False
    )
    snapshot: Mapped[str] = mapped_column(String(10), nullable=False)
    symbol_id: Mapped[str] = mapped_column(String(2000), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
