from typing import Any, Dict, List, Optional
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.database import get_db
from app.models.github import (
    GitHubAnalysisTask,
    PullRequest,
    Repository,
)
from app.schemas.github import (
    AnalysisJobAcceptedResponse,
    AnalysisJobResultsResponse,
    AnalysisJobStatusResponse,
    AnalysisStageStatusResponse,
    AnalyzePRRequest,
    FileChangeResponse,
    GitHubConnectionResponse,
    ProcessedFileResponse,
    PullRequestResponse,
    RepositoryCreate,
    RepositoryResponse,
)
from app.services.file_classifier import process_changed_files
from app.services.github_service import GitHubService, GitHubServiceError

router = APIRouter(tags=["GitHub"])


@router.post("/repositories", response_model=RepositoryResponse, status_code=status.HTTP_201_CREATED)
def register_repository(repository_in: RepositoryCreate, db: Session = Depends(get_db)) -> RepositoryResponse:
    owner = repository_in.owner.casefold()
    name = repository_in.name.casefold()
    existing = db.query(Repository).filter(
        func.lower(Repository.owner) == owner,
        func.lower(Repository.name) == name,
    ).first()
    if existing:
        raise HTTPException(status.HTTP_409_CONFLICT, f"Repository '{owner}/{name}' is already registered")

    repository = Repository(
        name=name,
        owner=owner,
        url=str(repository_in.url).rstrip("/"),
        default_branch=repository_in.default_branch,
        provider=repository_in.provider,
    )
    db.add(repository)
    try:
        db.commit()
        db.refresh(repository)
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, f"Repository '{owner}/{name}' is already registered") from exc
    return repository


@router.get("/repositories", response_model=List[RepositoryResponse])
def list_repositories(db: Session = Depends(get_db)) -> List[RepositoryResponse]:
    return db.query(Repository).order_by(Repository.owner, Repository.name).all()


@router.delete(
    "/repositories/{repository_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a registered repository",
)
def delete_repository(repository_id: int, db: Session = Depends(get_db)) -> None:
    repository = db.query(Repository).filter(Repository.id == repository_id).first()
    if repository is None:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            f"Repository with ID {repository_id} is not registered",
        )

    db.delete(repository)
    db.commit()


@router.get("/github/connection", response_model=GitHubConnectionResponse)
def verify_github_connection(
    repository: Optional[str] = Query(None),
    db: Session = Depends(get_db),
) -> GitHubConnectionResponse:
    if repository:
        repo = _find_repository(db, repository)
        provider = repo.provider
        repository_url = repo.url
    else:
        provider = "github_cloud"
        repository_url = "https://github.com"
    try:
        service = GitHubService(repository_url=repository_url, provider=provider)
        user = service.check_connection()
    except GitHubServiceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    return GitHubConnectionResponse(connected=True, login=user["login"], provider=provider)


@router.post(
    "/analyze-pr",
    response_model=AnalysisJobAcceptedResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def analyze_pull_request(
    request: AnalyzePRRequest,
    db: Session = Depends(get_db),
) -> AnalysisJobAcceptedResponse:
    repository = _find_repository(db, request.repository)
    task = GitHubAnalysisTask(
        id=str(uuid4()),
        repository_id=repository.id,
        pr_number=request.pr_number,
        status="QUEUED",
        progress=0,
    )
    db.add(task)
    db.commit()
    return AnalysisJobAcceptedResponse(
        job_id=task.id,
        status="QUEUED",
        repository_id=repository.id,
        repository=repository.full_name,
        pr_number=request.pr_number,
        status_url=f"/analysis-jobs/{task.id}",
        results_url=f"/analysis-jobs/{task.id}/results",
    )


@router.get(
    "/analysis-jobs/{job_id}",
    response_model=AnalysisJobStatusResponse,
)
def get_analysis_job_status(
    job_id: str,
    db: Session = Depends(get_db),
) -> AnalysisJobStatusResponse:
    task = _find_analysis_task(db, job_id)
    repository = db.get(Repository, task.repository_id)
    if repository is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Analysis repository was not found")
    return AnalysisJobStatusResponse(
        job_id=task.id,
        repository_id=repository.id,
        repository=repository.full_name,
        pr_number=task.pr_number,
        analysis_job_id=task.analysis_job_id,
        status=task.status,
        current_stage=task.current_stage,
        progress=task.progress,
        warnings=task.warnings or [],
        errors=task.errors or [],
        metrics=task.metrics or {},
        attempt_count=task.attempt_count,
        created_at=task.created_at,
        started_at=task.started_at,
        finished_at=task.finished_at,
        stages=[
            AnalysisStageStatusResponse(
                stage_key=stage.stage_key,
                status=stage.status,
                progress=stage.progress,
                warnings=stage.warnings or [],
                errors=stage.errors or [],
                metrics=stage.metrics or {},
                result_available=stage.result is not None,
                created_at=stage.created_at,
                started_at=stage.started_at,
                finished_at=stage.finished_at,
            )
            for stage in task.stages
        ],
    )


@router.get(
    "/analysis-jobs/{job_id}/results",
    response_model=AnalysisJobResultsResponse,
)
def get_analysis_job_results(
    job_id: str,
    db: Session = Depends(get_db),
) -> AnalysisJobResultsResponse:
    task = _find_analysis_task(db, job_id)
    stage_results = {
        stage.stage_key: stage.result
        for stage in task.stages
    }
    return AnalysisJobResultsResponse(
        job_id=task.id,
        status=task.status,
        current_stage=task.current_stage,
        progress=task.progress,
        analysis=_build_persisted_analysis(db, task, stage_results),
        stages=stage_results,
    )


@router.get("/repositories/{repository_id}/pull-requests/{pr_number}", response_model=PullRequestResponse)
def get_imported_pull_request(repository_id: int, pr_number: int, db: Session = Depends(get_db)) -> PullRequestResponse:
    pull_request = db.query(PullRequest).filter(
        PullRequest.repository_id == repository_id,
        PullRequest.pr_number == pr_number,
    ).first()
    if not pull_request:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            f"Pull request #{pr_number} has not been imported for repository {repository_id}",
        )
    return PullRequestResponse(
        pr_number=pull_request.pr_number,
        title=pull_request.title,
        description=pull_request.description,
        author=pull_request.author,
        status=pull_request.status,
        base_branch=pull_request.base_branch,
        head_branch=pull_request.head_branch,
        created_at=pull_request.created_at,
        merged_at=pull_request.merged_at,
        diff=pull_request.diff,
        changed_files=[
            FileChangeResponse(
                file_path=file.file_path,
                previous_filename=file.previous_filename,
                change_type=file.change_type,
                lines_added=file.lines_added,
                lines_deleted=file.lines_deleted,
            )
            for file in pull_request.file_changes
        ],
        processed_files=[
            ProcessedFileResponse(**item)
            for item in process_changed_files(pull_request.file_changes)
        ],
        commits=[commit.commit_sha for commit in pull_request.commits],
    )


def _find_repository(db: Session, repository_name: str) -> Repository:
    normalized = repository_name.strip().casefold()
    if "/" in normalized:
        owner, name = normalized.split("/", 1)
        repository = db.query(Repository).filter(
            func.lower(Repository.owner) == owner,
            func.lower(Repository.name) == name,
        ).first()
    else:
        matches = db.query(Repository).filter(
            func.lower(Repository.name) == normalized
        ).order_by(Repository.id.asc()).limit(2).all()
        if len(matches) > 1:
            raise HTTPException(status.HTTP_409_CONFLICT, "Repository name is ambiguous; use the owner/name form")
        repository = matches[0] if matches else None
    if repository is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Repository '{repository_name}' is not registered")
    return repository


def _find_analysis_task(db: Session, job_id: str) -> GitHubAnalysisTask:
    task = db.query(GitHubAnalysisTask).filter(
        GitHubAnalysisTask.id == job_id
    ).first()
    if task is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Analysis job '{job_id}' was not found")
    return task


def _build_persisted_analysis(
    db: Session,
    task: GitHubAnalysisTask,
    stage_results: Dict[str, Optional[Dict[str, Any]]],
) -> Optional[Dict[str, Any]]:
    imported = stage_results.get("pr_import")
    classification = stage_results.get("file_classification")
    ast_result = stage_results.get("ast_analysis")
    if not imported or not classification or not ast_result:
        return None

    repository = db.get(Repository, task.repository_id)
    if repository is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Analysis repository was not found")
    dependency_result = stage_results.get("dependency_analysis")
    if dependency_result and dependency_result.get("status") == "EMPTY_DIFF":
        dependency_result = None

    return {
        "repository": repository.full_name,
        "pr_number": task.pr_number,
        "analysis_job_id": imported.get("analysis_job_id"),
        "changed_files": [
            item["file_path"] for item in imported.get("changed_files", [])
        ],
        "processed_files": classification.get("processed_files", []),
        "commits": [
            item["commit_sha"] for item in imported.get("commits", [])
        ],
        "status": task.status,
        "base_commit": imported.get("base_commit"),
        "head_commit": imported.get("head_commit"),
        "classification_summary": classification.get("classification_summary", {}),
        "ast_analysis": {
            "analysis_job_id": imported.get("analysis_job_id"),
            "base_commit": imported.get("base_commit"),
            "head_commit": imported.get("head_commit"),
            "files": ast_result.get("files", []),
        },
        "dependency_analysis": dependency_result,
        "errors": task.errors or [],
        "warnings": task.warnings or [],
    }