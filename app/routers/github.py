from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.database import get_db
from app.models.github import PullRequest, Repository
from app.schemas.github import (
    ASTFileAnalysisResponse,
    AnalyzePRRequest,
    AnalyzePRResponse,
    FileChangeResponse,
    GitHubConnectionResponse,
    ProcessedFileResponse,
    PullRequestASTAnalysisResponse,
    DependencyAnalysisResponse,
    PullRequestResponse,
    RepositoryCreate,
    RepositoryResponse,
)
from app.services.file_classifier import process_changed_files
from app.services.github_service import GitHubService, GitHubServiceError
from app.services.pipeline_orchestrator import run_github_pr_pipeline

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


@router.post("/analyze-pr", response_model=AnalyzePRResponse)
def analyze_pull_request(request: AnalyzePRRequest, db: Session = Depends(get_db)) -> AnalyzePRResponse:
    repository = _find_repository(db, request.repository)
    try:
        service = GitHubService(repository_url=repository.url, provider=repository.provider)
        result = run_github_pr_pipeline(
            db,
            repository,
            request.pr_number,
            service,
        )
    except GitHubServiceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    return AnalyzePRResponse(
        repository=result["repository"],
        pr_number=result["pr_number"],
        analysis_job_id=result["analysis_job_id"],
        changed_files=result["changed_files"],
        processed_files=[ProcessedFileResponse(**item) for item in result["processed_files"]],
        commits=result["commits"],
        status=result["status"],
        ast_analysis=PullRequestASTAnalysisResponse(
            analysis_job_id=result["analysis_job_id"],
            base_commit=result["base_commit"],
            head_commit=result["head_commit"],
            files=[ASTFileAnalysisResponse(**item) for item in result["ast_analysis"]["files"]],
        ),
        base_commit=result["base_commit"],
        head_commit=result["head_commit"],
        classification_summary=result["classification_summary"],
        dependency_analysis=(
            DependencyAnalysisResponse(**result["dependency_analysis"])
            if result["dependency_analysis"] is not None
            else None
        ),
        errors=result["errors"],
        warnings=result["warnings"],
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