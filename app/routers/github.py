from collections import deque
from typing import Any, Dict, List, Literal, Optional
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.database import get_db
from app.models.github import (
    GitHubAnalysisTask,
    GitHubDependencyGraphEdge,
    GitHubDependencyGraphNode,
    GitHubDependencyImpactMetric,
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


@router.get("/analysis-jobs/{job_id}/dependencies")
def get_dependency_graph(
    job_id: str,
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    return _get_dependency_result(db, job_id)


@router.get("/analysis-jobs/{job_id}/dependencies/impact")
def get_dependency_impact(
    job_id: str,
    symbol_id: str = Query(..., min_length=1),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    task = _find_analysis_task(db, job_id)
    persisted_impact = db.query(GitHubDependencyImpactMetric).filter(
        GitHubDependencyImpactMetric.task_id == task.id,
        GitHubDependencyImpactMetric.symbol_id == symbol_id,
        GitHubDependencyImpactMetric.snapshot == "head",
    ).first()
    if persisted_impact is None:
        persisted_impact = db.query(GitHubDependencyImpactMetric).filter(
            GitHubDependencyImpactMetric.task_id == task.id,
            GitHubDependencyImpactMetric.symbol_id == symbol_id,
            GitHubDependencyImpactMetric.snapshot == "base",
        ).first()
    if persisted_impact is not None:
        impact = dict(persisted_impact.payload)
        impact.pop("symbol", None)
        impact.pop("direct_caller_ids", None)
        return {"symbol_id": symbol_id, **impact}

    dependency = _get_dependency_result(db, job_id)
    impact = dependency.get("impact_by_symbol", {}).get(symbol_id)
    if impact is None:
        deleted_impact = next(
            (
                item.get("impact")
                for item in dependency.get("deleted_symbol_impacts", [])
                if item.get("symbol", {}).get("node_id") == symbol_id
            ),
            None,
        )
        impact = deleted_impact
    if impact is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Impact metrics were not found for this symbol")
    return {"symbol_id": symbol_id, **impact}


@router.get("/analysis-jobs/{job_id}/dependencies/traverse")
def traverse_dependencies(
    job_id: str,
    symbol_id: str = Query(..., min_length=1),
    direction: Literal["callers", "callees"] = Query("callers"),
    max_depth: int = Query(5, ge=1, le=50),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    task = _find_analysis_task(db, job_id)
    base_impact = db.query(GitHubDependencyImpactMetric).filter(
        GitHubDependencyImpactMetric.task_id == task.id,
        GitHubDependencyImpactMetric.snapshot == "base",
        GitHubDependencyImpactMetric.symbol_id == symbol_id,
    ).first()
    snapshot = "base" if base_impact is not None else "head"
    root = db.query(GitHubDependencyGraphNode).filter(
        GitHubDependencyGraphNode.task_id == task.id,
        GitHubDependencyGraphNode.snapshot == snapshot,
        GitHubDependencyGraphNode.node_id == symbol_id,
    ).first()
    if root is None and snapshot == "head":
        root = db.query(GitHubDependencyGraphNode).filter(
            GitHubDependencyGraphNode.task_id == task.id,
            GitHubDependencyGraphNode.snapshot == "base",
            GitHubDependencyGraphNode.node_id == symbol_id,
        ).first()
        if root is not None:
            snapshot = "base"
    if root is None:
        dependency = _get_dependency_result(db, job_id)
        legacy_nodes = {
            node["id"]: node for node in dependency.get("dependency_nodes", [])
        }
        legacy_deleted = next(
            (
                item for item in dependency.get("deleted_symbol_impacts", [])
                if item.get("symbol", {}).get("node_id") == symbol_id
            ),
            None,
        )
        if legacy_deleted:
            legacy_nodes.update(
                {
                    node["id"]: node
                    for node in legacy_deleted.get("caller_nodes", [])
                    + ([legacy_deleted["node"]] if legacy_deleted.get("node") else [])
                }
            )
        if symbol_id not in legacy_nodes:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Dependency symbol was not found")
        # Older jobs have no normalized snapshot; retain their previous traversal behavior.
        return _traverse_legacy_dependency_graph(
            job_id, symbol_id, direction, max_depth, dependency, legacy_nodes, legacy_deleted
        )

    depths = {symbol_id: 0}
    queue = deque([symbol_id])
    relationships: dict[str, Dict[str, Any]] = {}
    while queue:
        current = queue.popleft()
        if depths[current] >= max_depth:
            continue
        edge_query = db.query(GitHubDependencyGraphEdge).filter(
            GitHubDependencyGraphEdge.task_id == task.id,
            GitHubDependencyGraphEdge.snapshot == snapshot,
            GitHubDependencyGraphEdge.relationship_type == "call",
        )
        if direction == "callers":
            adjacent_edges = edge_query.filter(
                GitHubDependencyGraphEdge.target_id == current
            ).all()
            neighbors = [(edge.source_id, edge) for edge in adjacent_edges]
        else:
            adjacent_edges = edge_query.filter(
                GitHubDependencyGraphEdge.source_id == current
            ).all()
            neighbors = [(edge.target_id, edge) for edge in adjacent_edges]
        for neighbor, edge in neighbors:
            next_depth = depths[current] + 1
            if neighbor not in depths:
                depths[neighbor] = next_depth
                queue.append(neighbor)
            if depths[neighbor] == next_depth:
                relationships[edge.edge_id] = edge.payload

    nodes = db.query(GitHubDependencyGraphNode).filter(
        GitHubDependencyGraphNode.task_id == task.id,
        GitHubDependencyGraphNode.snapshot == snapshot,
        GitHubDependencyGraphNode.node_id.in_(depths.keys()),
    ).all()
    nodes_by_id = {node.node_id: node.payload for node in nodes}
    if symbol_id not in nodes_by_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Dependency symbol was not found")
    reachable_ids = sorted(depths)
    return {
        "job_id": job_id,
        "symbol_id": symbol_id,
        "direction": direction,
        "max_depth": max_depth,
        "depth_by_symbol": depths,
        "nodes": [nodes_by_id[node_id] for node_id in reachable_ids if node_id in nodes_by_id],
        "relationships": list(relationships.values()),
    }


@router.get("/analysis-jobs/{job_id}/dependencies/evidence")
def get_dependency_evidence(
    job_id: str,
    edge_id: str = Query(..., min_length=1),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    task = _find_analysis_task(db, job_id)
    persisted_edge = db.query(GitHubDependencyGraphEdge).filter(
        GitHubDependencyGraphEdge.task_id == task.id,
        GitHubDependencyGraphEdge.edge_id == edge_id,
    ).first()
    edge = persisted_edge.payload if persisted_edge is not None else None
    if edge is None:
        dependency = _get_dependency_result(db, job_id)
        edge = next(
            (item for item in dependency.get("dependency_edges", []) if item.get("id") == edge_id),
            None,
        )
        if edge is None:
            edge = next(
                (
                    relationship
                    for impact in dependency.get("deleted_symbol_impacts", [])
                    for relationship in impact.get("relationships", [])
                    if relationship.get("id") == edge_id
                ),
                None,
            )
    if edge is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Dependency evidence was not found")
    return edge


@router.get("/analysis-jobs/{job_id}/dependencies/modules")
def get_dependency_modules(
    job_id: str,
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    dependency = _get_dependency_result(db, job_id)
    return {
        "modules": dependency.get("modules", []),
        "relationships": dependency.get("module_relationships", []),
    }


@router.get("/analysis-jobs/{job_id}/dependencies/components")
def get_dependency_components(
    job_id: str,
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    dependency = _get_dependency_result(db, job_id)
    return {
        "components": dependency.get("components", []),
        "relationships": dependency.get("component_relationships", []),
    }


@router.get("/analysis-jobs/{job_id}/dependencies/ambiguities")
def get_dependency_ambiguities(
    job_id: str,
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    dependency = _get_dependency_result(db, job_id)
    unresolved = dependency.get("unresolved_relationships", [])
    return {
        "ambiguous": [item for item in unresolved if item.get("confidence") == "AMBIGUOUS"],
        "unresolved": [item for item in unresolved if item.get("confidence") != "AMBIGUOUS"],
    }


@router.get("/analysis-jobs/{job_id}/dependencies/metrics")
def get_dependency_metrics(
    job_id: str,
    symbol_id: Optional[str] = Query(None),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    dependency = _get_dependency_result(db, job_id)
    metrics = dependency.get("impact_by_symbol", {})
    if symbol_id is not None:
        if symbol_id not in metrics:
            deleted_impact = next(
                (
                    item.get("impact")
                    for item in dependency.get("deleted_symbol_impacts", [])
                    if item.get("symbol", {}).get("node_id") == symbol_id
                ),
                None,
            )
            if deleted_impact is None:
                raise HTTPException(status.HTTP_404_NOT_FOUND, "Impact metrics were not found for this symbol")
            metrics = {symbol_id: deleted_impact}
        else:
            metrics = {symbol_id: metrics[symbol_id]}
    return {"graph": dependency.get("graph_metrics", {}), "symbols": metrics}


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


def _traverse_legacy_dependency_graph(
    job_id: str,
    symbol_id: str,
    direction: Literal["callers", "callees"],
    max_depth: int,
    dependency: Dict[str, Any],
    nodes: Dict[str, Dict[str, Any]],
    deleted_impact: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    is_deleted = deleted_impact is not None
    adjacency: Dict[str, list[str]] = {}
    edge_by_pair: Dict[tuple[str, str], list[Dict[str, Any]]] = {}
    source_edges = (
        deleted_impact.get("relationships", [])
        if is_deleted
        else dependency.get("dependency_edges", [])
    )
    for edge in source_edges:
        source, target = (
            (edge["callee"], edge["caller"])
            if direction == "callers"
            else (edge["caller"], edge["callee"])
        )
        adjacency.setdefault(source, []).append(target)
        edge_by_pair.setdefault((source, target), []).append(edge)

    depths = {symbol_id: 0}
    queue = deque([symbol_id])
    while queue:
        current = queue.popleft()
        if depths[current] >= max_depth:
            continue
        for neighbor in adjacency.get(current, []):
            if neighbor not in depths:
                depths[neighbor] = depths[current] + 1
                queue.append(neighbor)

    relationships = []
    for (source, target), edges in edge_by_pair.items():
        if source in depths and target in depths and depths[target] == depths[source] + 1:
            relationships.extend(edges)
    reachable_ids = sorted(depths)
    return {
        "job_id": job_id,
        "symbol_id": symbol_id,
        "direction": direction,
        "max_depth": max_depth,
        "depth_by_symbol": depths,
        "nodes": [nodes[node_id] for node_id in reachable_ids],
        "relationships": relationships,
    }


def _get_dependency_result(db: Session, job_id: str) -> Dict[str, Any]:
    task = _find_analysis_task(db, job_id)
    stage = next(
        (item for item in task.stages if item.stage_key == "dependency_analysis"),
        None,
    )
    if stage is None or not stage.result or stage.result.get("status") == "EMPTY_DIFF":
        raise HTTPException(status.HTTP_409_CONFLICT, "Dependency analysis is not available for this job yet")

    result = dict(stage.result)
    node_rows = db.query(GitHubDependencyGraphNode).filter(
        GitHubDependencyGraphNode.task_id == task.id
    ).all()
    edge_rows = db.query(GitHubDependencyGraphEdge).filter(
        GitHubDependencyGraphEdge.task_id == task.id
    ).all()
    impact_rows = db.query(GitHubDependencyImpactMetric).filter(
        GitHubDependencyImpactMetric.task_id == task.id
    ).all()
    if not node_rows and not edge_rows and not impact_rows:
        return result

    result["dependency_nodes"] = [
        row.payload
        for row in node_rows
        if row.snapshot == "head"
        and row.node_type in {"function", "class", "interface", "method", "symbol"}
    ]
    result["symbol_registry"] = result["dependency_nodes"]
    result["modules"] = [
        row.payload for row in node_rows if row.snapshot == "head" and row.node_type == "module"
    ]
    result["components"] = [
        row.payload for row in node_rows if row.snapshot == "head" and row.node_type == "component"
    ]
    head_edges = [row for row in edge_rows if row.snapshot == "head"]
    result["dependency_edges"] = [
        row.payload for row in head_edges if row.relationship_type == "call"
    ]
    result["module_relationships"] = [
        row.payload for row in head_edges if row.relationship_type == "module_dependency"
    ]
    result["component_relationships"] = [
        row.payload for row in head_edges if row.relationship_type == "component_dependency"
    ]
    result["containment_relationships"] = [
        row.payload for row in head_edges if row.relationship_type == "containment"
    ]
    result["impact_by_symbol"] = {
        row.symbol_id: row.payload
        for row in impact_rows
        if row.snapshot == "head"
    }

    base_nodes = {
        row.node_id: row.payload
        for row in node_rows
        if row.snapshot == "base"
    }
    base_edges = [
        row.payload for row in edge_rows if row.snapshot == "base"
    ]
    base_impacts = {
        row.symbol_id: row.payload
        for row in impact_rows
        if row.snapshot == "base"
    }
    for deleted in result.get("deleted_symbol_impacts", []):
        symbol = deleted.get("symbol", {}) if isinstance(deleted, dict) else {}
        symbol_id = symbol.get("node_id") if isinstance(symbol, dict) else None
        if not isinstance(symbol_id, str):
            continue
        deleted["node"] = base_nodes.get(symbol_id, deleted.get("node"))
        base_impact = base_impacts.get(symbol_id)
        if base_impact:
            deleted["impact"] = {
                key: value for key, value in base_impact.items()
                if key not in {"symbol", "direct_caller_ids"}
            }
            deleted["direct_caller_ids"] = base_impact.get("direct_caller_ids", [])
            impacted_ids = set(base_impact.get("impacted_symbol_ids", []))
            deleted["caller_nodes"] = [
                base_nodes[node_id] for node_id in impacted_ids if node_id in base_nodes
            ]
            relevant_ids = impacted_ids | {symbol_id}
            deleted["relationships"] = [
                edge
                for edge in base_edges
                if edge.get("caller") in relevant_ids and edge.get("callee") in relevant_ids
            ]
    return result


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