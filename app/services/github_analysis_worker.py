"""Database-backed worker for asynchronous GitHub pull-request analysis."""

import logging
import os
import threading
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, Optional
from uuid import uuid4

from sqlalchemy import and_, func, or_, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.database import SessionLocal
from app.models.github import (
    GitHubAnalysisJob,
    GitHubAnalysisStage,
    GitHubAnalysisTask,
    Repository,
)
from app.services.github_service import GitHubService
from app.services.pipeline_orchestrator import (
    PipelineStageUpdate,
    run_github_pr_pipeline,
)


logger = logging.getLogger(__name__)
STAGE_ORDER = (
    "pr_import",
    "file_classification",
    "ast_analysis",
    "repository_indexing",
    "dependency_analysis",
    "finalization",
)
TASK_LEASE_SECONDS = 300


class GitHubAnalysisWorker:
    def __init__(
        self,
        poll_interval: float = 1.0,
        session_factory: Callable[[], Session] = SessionLocal,
    ):
        self.worker_id = f"{os.getpid()}-{uuid4()}"
        self.poll_interval = poll_interval
        self.session_factory = session_factory
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run,
            name="github-analysis-worker",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=5)

    def _run(self) -> None:
        while not self._stop_event.is_set():
            try:
                task_id = self._claim_task()
            except SQLAlchemyError:
                logger.exception("Could not claim a GitHub analysis task")
                self._stop_event.wait(self.poll_interval)
                continue
            if task_id is None:
                self._stop_event.wait(self.poll_interval)
                continue
            try:
                self._process_task(task_id)
            except Exception:
                logger.exception("GitHub analysis worker failed while processing task %s", task_id)

    def _claim_task(self) -> Optional[str]:
        now = datetime.now(timezone.utc)
        claimable = or_(
            GitHubAnalysisTask.status == "QUEUED",
            and_(
                GitHubAnalysisTask.status == "RUNNING",
                or_(
                    GitHubAnalysisTask.lease_expires_at.is_(None),
                    GitHubAnalysisTask.lease_expires_at <= now,
                ),
            ),
        )
        with self.session_factory() as db:
            candidate = (
                db.query(GitHubAnalysisTask.id)
                .filter(claimable)
                .order_by(GitHubAnalysisTask.created_at.asc())
                .first()
            )
            if candidate is None:
                db.rollback()
                return None

            claimed = db.execute(
                update(GitHubAnalysisTask)
                .where(GitHubAnalysisTask.id == candidate[0], claimable)
                .values(
                    status="RUNNING",
                    worker_id=self.worker_id,
                    attempt_count=GitHubAnalysisTask.attempt_count + 1,
                    started_at=func.coalesce(GitHubAnalysisTask.started_at, now),
                    lease_expires_at=now + timedelta(seconds=TASK_LEASE_SECONDS),
                )
            )
            db.commit()
            return candidate[0] if claimed.rowcount == 1 else None

    def _process_task(self, task_id: str) -> None:
        with self.session_factory() as db:
            task = (
                db.query(GitHubAnalysisTask)
                .filter(
                    GitHubAnalysisTask.id == task_id,
                    GitHubAnalysisTask.worker_id == self.worker_id,
                )
                .first()
            )
            if task is None:
                return
            repository = db.query(Repository).filter(
                Repository.id == task.repository_id
            ).first()
            if repository is None:
                self._mark_failed(task_id, "Registered repository no longer exists")
                return
            repository_owner = repository.owner
            repository_name = repository.name
            repository_url = repository.url
            provider = repository.provider
            repository_id = repository.id
            pr_number = task.pr_number

        heartbeat_stop = threading.Event()
        heartbeat = threading.Thread(
            target=self._heartbeat,
            args=(task_id, heartbeat_stop),
            name=f"github-analysis-heartbeat-{task_id}",
            daemon=True,
        )
        heartbeat.start()
        try:
            with self.session_factory() as db:
                repository = db.query(Repository).filter(
                    Repository.id == repository_id
                ).first()
                if repository is None:
                    raise RuntimeError("Registered repository no longer exists")
                service = GitHubService(
                    repository_url=repository_url,
                    provider=provider,
                )
                result = run_github_pr_pipeline(
                    db,
                    repository,
                    pr_number,
                    service,
                    stage_callback=lambda update_value: self._persist_stage_update(
                        task_id,
                        update_value,
                    ),
                )
            self._mark_completed(task_id, result)
        except Exception as exc:
            logger.exception(
                "GitHub analysis task %s failed for %s/%s#%s",
                task_id,
                repository_owner,
                repository_name,
                pr_number,
            )
            self._mark_failed(task_id, str(exc) or exc.__class__.__name__)
        finally:
            heartbeat_stop.set()
            heartbeat.join(timeout=2)

    def _heartbeat(self, task_id: str, stop_event: threading.Event) -> None:
        interval = max(1, TASK_LEASE_SECONDS // 3)
        while not stop_event.wait(interval):
            now = datetime.now(timezone.utc)
            try:
                with self.session_factory() as db:
                    db.execute(
                        update(GitHubAnalysisTask)
                        .where(
                            GitHubAnalysisTask.id == task_id,
                            GitHubAnalysisTask.worker_id == self.worker_id,
                            GitHubAnalysisTask.status == "RUNNING",
                        )
                        .values(
                            lease_expires_at=now + timedelta(seconds=TASK_LEASE_SECONDS)
                        )
                    )
                    db.commit()
            except SQLAlchemyError:
                logger.exception("Could not renew lease for GitHub analysis task %s", task_id)

    def _persist_stage_update(
        self,
        task_id: str,
        update_value: PipelineStageUpdate,
    ) -> None:
        now = datetime.now(timezone.utc)
        with self.session_factory() as db:
            task = (
                db.query(GitHubAnalysisTask)
                .filter(
                    GitHubAnalysisTask.id == task_id,
                    GitHubAnalysisTask.worker_id == self.worker_id,
                    GitHubAnalysisTask.status == "RUNNING",
                )
                .first()
            )
            if task is None:
                raise RuntimeError("GitHub analysis task lease was lost")

            stage = (
                db.query(GitHubAnalysisStage)
                .filter(
                    GitHubAnalysisStage.task_id == task_id,
                    GitHubAnalysisStage.stage_key == update_value.stage_key,
                )
                .first()
            )
            if stage is None:
                stage = GitHubAnalysisStage(
                    task_id=task_id,
                    stage_key=update_value.stage_key,
                    status=update_value.status,
                    created_at=now,
                )
                db.add(stage)
            elif update_value.status == "RUNNING" and stage.status != "RUNNING":
                stage.result = None
                stage.warnings = []
                stage.errors = []
                stage.metrics = {}
                stage.started_at = now
                stage.finished_at = None

            stage.status = update_value.status
            stage.progress = max(0, min(100, update_value.progress))
            stage.warnings = update_value.warnings
            stage.errors = update_value.errors
            if update_value.result is not None:
                stage.result = update_value.result
            if update_value.metrics:
                stage.metrics = {**(stage.metrics or {}), **update_value.metrics}
            if update_value.status == "RUNNING" and stage.started_at is None:
                stage.started_at = now
            if update_value.status in {"COMPLETED", "FAILED", "PARTIALLY_COMPLETED"}:
                stage.finished_at = now

            task.current_stage = update_value.stage_key
            task.progress = _overall_progress(update_value.stage_key, stage.progress)
            if update_value.stage_key == "pr_import" and update_value.result:
                task.analysis_job_id = update_value.result.get("analysis_job_id")
            task.lease_expires_at = now + timedelta(seconds=TASK_LEASE_SECONDS)
            task.metrics = {
                **(task.metrics or {}),
                "stages": {
                    **(task.metrics or {}).get("stages", {}),
                    update_value.stage_key: stage.metrics or {},
                },
            }
            task.warnings = _aggregate_stage_messages(db, task_id, "warnings", stage)
            task.errors = _aggregate_stage_messages(db, task_id, "errors", stage)
            db.commit()

    def _mark_completed(self, task_id: str, result: Dict[str, Any]) -> None:
        now = datetime.now(timezone.utc)
        with self.session_factory() as db:
            task = (
                db.query(GitHubAnalysisTask)
                .filter(
                    GitHubAnalysisTask.id == task_id,
                    GitHubAnalysisTask.worker_id == self.worker_id,
                )
                .first()
            )
            if task is None:
                return
            task.status = result["status"]
            task.current_stage = "finalization"
            task.progress = 100
            task.finished_at = now
            task.lease_expires_at = None
            task.metrics = {
                **(task.metrics or {}),
                "total_duration_ms": _duration_ms(task.started_at, now),
            }
            if task.analysis_job_id:
                analysis_job = db.get(GitHubAnalysisJob, task.analysis_job_id)
                if analysis_job is not None:
                    analysis_job.status = result["status"]
            db.commit()

    def _mark_failed(self, task_id: str, error: str) -> None:
        now = datetime.now(timezone.utc)
        with self.session_factory() as db:
            task = (
                db.query(GitHubAnalysisTask)
                .filter(
                    GitHubAnalysisTask.id == task_id,
                    GitHubAnalysisTask.worker_id == self.worker_id,
                )
                .first()
            )
            if task is None:
                return
            task.status = "FAILED"
            task.errors = list(dict.fromkeys([*(task.errors or []), error]))
            task.finished_at = now
            task.lease_expires_at = None
            if task.current_stage:
                stage = (
                    db.query(GitHubAnalysisStage)
                    .filter(
                        GitHubAnalysisStage.task_id == task_id,
                        GitHubAnalysisStage.stage_key == task.current_stage,
                    )
                    .first()
                )
                if stage is not None and stage.status == "RUNNING":
                    stage.status = "FAILED"
                    stage.errors = list(dict.fromkeys([*(stage.errors or []), error]))
                    stage.finished_at = now
                    stage.metrics = {
                        **(stage.metrics or {}),
                        "duration_ms": _duration_ms(stage.started_at, now),
                    }
            task.metrics = {
                **(task.metrics or {}),
                "failed_at": now.isoformat(),
            }
            if task.analysis_job_id:
                analysis_job = db.get(GitHubAnalysisJob, task.analysis_job_id)
                if analysis_job is not None:
                    analysis_job.status = "FAILED"
            db.commit()


def _overall_progress(stage_key: str, stage_progress: int) -> int:
    index = STAGE_ORDER.index(stage_key)
    return min(100, round((index + stage_progress / 100) * 100 / len(STAGE_ORDER)))


def _duration_ms(started_at: Optional[datetime], finished_at: datetime) -> Optional[int]:
    if started_at is None:
        return None
    if started_at.tzinfo is None:
        started_at = started_at.replace(tzinfo=timezone.utc)
    return round((finished_at - started_at).total_seconds() * 1000)


def _aggregate_stage_messages(
    db: Session,
    task_id: str,
    field_name: str,
    current_stage: GitHubAnalysisStage,
) -> list[str]:
    stages = (
        db.query(GitHubAnalysisStage)
        .filter(GitHubAnalysisStage.task_id == task_id)
        .all()
    )
    messages = []
    for stage in stages:
        messages.extend(getattr(stage, field_name) or [])
    if current_stage not in stages:
        messages.extend(getattr(current_stage, field_name) or [])
    return list(dict.fromkeys(messages))


_worker: Optional[GitHubAnalysisWorker] = None
_worker_lock = threading.Lock()


def start_github_analysis_worker() -> GitHubAnalysisWorker:
    global _worker
    with _worker_lock:
        if _worker is None:
            _worker = GitHubAnalysisWorker()
        _worker.start()
        return _worker


def stop_github_analysis_worker() -> None:
    global _worker
    with _worker_lock:
        if _worker is not None:
            _worker.stop()
            _worker = None
