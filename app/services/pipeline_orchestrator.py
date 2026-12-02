"""Unified orchestration for GitHub PR backend analysis."""

import posixpath
import json
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, Dict, Iterable, List, Optional
from uuid import uuid4

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.github import FileChange, GitHubAnalysisJob, GitHubCommit, PullRequest
from app.services.ast_analysis import (
    ParsedSourceArtifact,
    analyze_processed_files_with_artifacts,
)
from app.services.dependency_analysis import (
    analyze_dependencies,
    build_repository_symbol_index,
)
from app.services.file_classifier import process_changed_files
from app.services.github_service import GitHubService, GitHubServiceError


@dataclass
class PipelineStageUpdate:
    stage_key: str
    status: str
    progress: int = 0
    result: Optional[Dict[str, Any]] = None
    warnings: List[str] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)
    metrics: Dict[str, Any] = field(default_factory=dict)


def run_github_pr_pipeline(
    db: Session,
    repository: Any,
    pr_number: int,
    service: GitHubService,
    *,
    stage_callback: Optional[Callable[[PipelineStageUpdate], None]] = None,
) -> Dict[str, Any]:
    """Execute import, diff, classification, AST, and dependency stages."""
    pipeline_started = time.monotonic()
    _emit_stage(stage_callback, "pr_import", "RUNNING")
    db.commit()
    try:
        pull_request_data = service.fetch_pull_request(
            repository.owner,
            repository.name,
            pr_number,
        )
        commit_data = service.fetch_commits(
            repository.owner,
            repository.name,
            pr_number,
        )
        file_data = service.fetch_changed_files(
            repository.owner,
            repository.name,
            pr_number,
        )
        diff = service.fetch_diff(
            repository.owner,
            repository.name,
            pr_number,
        )
        imported = validate_pull_request_data(
            pull_request_data,
            commit_data,
            file_data,
            pr_number,
            diff,
        )
    except Exception as exc:
        db.rollback()
        _emit_stage(
            stage_callback,
            "pr_import",
            "FAILED",
            errors=[_error_message(exc)],
            metrics={"duration_ms": _elapsed_ms(pipeline_started)},
        )
        raise

    completeness_warnings = _get_changed_file_completeness_warnings(
        pull_request_data,
        file_data,
        getattr(service, "get_changed_file_retrieval_status", None),
    )

    pull_request = db.query(PullRequest).filter(
        PullRequest.repository_id == repository.id,
        PullRequest.pr_number == pr_number,
    ).first()
    if pull_request is None:
        pull_request = PullRequest(
            repository_id=repository.id,
            pr_number=pr_number,
            **imported["pull_request"],
        )
        db.add(pull_request)
        db.flush()
    else:
        for field, value in imported["pull_request"].items():
            setattr(pull_request, field, value)
        pull_request.file_changes = []
        db.flush()

    commits: List[GitHubCommit] = []
    for commit_data_item in imported["commits"]:
        commit = db.query(GitHubCommit).filter(
            GitHubCommit.repository_id == repository.id,
            GitHubCommit.commit_sha == commit_data_item["commit_sha"],
        ).first()
        if commit is None:
            commit = GitHubCommit(repository_id=repository.id, **commit_data_item)
            db.add(commit)
        else:
            for field, value in commit_data_item.items():
                setattr(commit, field, value)
        commits.append(commit)

    pull_request.commits = commits
    pull_request.file_changes = [
        FileChange(**file_change)
        for file_change in imported["file_changes"]
    ]

    job_id = str(uuid4())
    job = GitHubAnalysisJob(
        id=job_id,
        pull_request_id=pull_request.id,
        status="PROCESSING_DIFF",
    )
    db.add(job)
    try:
        db.commit()
        db.refresh(pull_request)
    except IntegrityError as exc:
        db.rollback()
        _emit_stage(
            stage_callback,
            "pr_import",
            "FAILED",
            errors=["GitHub pull request data conflicted with an existing import"],
            metrics={"duration_ms": _elapsed_ms(pipeline_started)},
        )
        raise GitHubServiceError(
            409,
            "GitHub pull request data conflicted with an existing import",
        ) from exc

    imported_result = {
        "analysis_job_id": job_id,
        "pull_request": {
            **imported["pull_request"],
            "created_at": imported["pull_request"]["created_at"].isoformat(),
            "merged_at": (
                imported["pull_request"]["merged_at"].isoformat()
                if imported["pull_request"]["merged_at"]
                else None
            ),
        },
        "base_commit": imported["base_commit"],
        "head_commit": imported["head_commit"],
        "commits": [
            {
                **item,
                "timestamp": item["timestamp"].isoformat(),
            }
            for item in imported["commits"]
        ],
        "changed_files": imported["file_changes"],
        "diff_available": True,
    }
    _emit_stage(
        stage_callback,
        "pr_import",
        "COMPLETED",
        progress=100,
        result=imported_result,
        warnings=completeness_warnings,
        metrics={
            "commit_count": len(imported["commits"]),
            "changed_file_count": len(imported["file_changes"]),
            "duration_ms": _elapsed_ms(pipeline_started),
        },
    )

    stage_started = time.monotonic()
    _set_analysis_job_status(db, job, "CLASSIFYING_FILES")
    _emit_stage(stage_callback, "file_classification", "RUNNING")
    processed_files = process_changed_files(imported["file_changes"])
    classification_counts: Dict[str, int] = {}
    for item in processed_files:
        classification = item["classification"]
        classification_counts[classification] = classification_counts.get(classification, 0) + 1
    _emit_stage(
        stage_callback,
        "file_classification",
        "COMPLETED",
        progress=100,
        result={
            "processed_files": processed_files,
            "classification_summary": classification_counts,
        },
        metrics={
            "processed_file_count": len(processed_files),
            "ast_eligible_count": sum(
                1 for item in processed_files if item["is_ast_eligible"]
            ),
            "duration_ms": _elapsed_ms(stage_started),
        },
    )

    ast_files: list[Dict[str, Any]] = []
    parsed_sources: list[ParsedSourceArtifact] = []
    warnings: list[str] = list(completeness_warnings)
    errors: list[str] = []

    eligible_count = sum(1 for item in processed_files if item["is_ast_eligible"])
    stage_started = time.monotonic()
    _set_analysis_job_status(db, job, "ANALYZING_AST")
    _emit_stage(stage_callback, "ast_analysis", "RUNNING")
    ast_files, parsed_sources = analyze_processed_files_with_artifacts(
        processed_files,
        base_commit=imported["base_commit"],
        head_commit=imported["head_commit"],
        fetch_source=lambda file_path, commit_sha: service.fetch_file_content(
            repository.owner,
            repository.name,
            file_path,
            commit_sha,
        ),
        progress_callback=_make_progress_callback(
            stage_callback,
            "ast_analysis",
        ),
    )
    ast_failures = [
        item["file_path"]
        for item in ast_files
        if item["parse_status"] not in {"success", "skipped"}
    ]
    if ast_failures:
        errors.extend(
            f"AST analysis failed or was incomplete: {path}"
            for path in ast_failures
        )
    _emit_stage(
        stage_callback,
        "ast_analysis",
        "COMPLETED",
        progress=100,
        result={
            "base_commit": imported["base_commit"],
            "head_commit": imported["head_commit"],
            "files": ast_files,
        },
        errors=errors,
        metrics={
            "file_count": len(ast_files),
            "parsed_file_count": sum(
                1 for item in ast_files if item["parse_status"] == "success"
            ),
            "duration_ms": _elapsed_ms(stage_started),
        },
    )

    stage_started = time.monotonic()
    _set_analysis_job_status(db, job, "ANALYZING_REPOSITORY_INDEX")
    _emit_stage(stage_callback, "repository_indexing", "RUNNING")
    repository_sources: list[ParsedSourceArtifact] = []
    index_warnings: list[str] = []
    component_manifest: Optional[Dict[str, Any]] = None
    if eligible_count:
        repository_tree: Optional[tuple[list[Dict[str, Any]], bool]] = None

        def fetch_repository_tree() -> tuple[list[Dict[str, Any]], bool]:
            nonlocal repository_tree
            if repository_tree is None:
                repository_tree = service.fetch_repository_tree(
                    repository.owner,
                    repository.name,
                    imported["head_commit"],
                )
            return repository_tree

        repository_sources, index_warnings = build_repository_symbol_index(
            processed_files,
            head_commit=imported["head_commit"],
            fetch_tree=fetch_repository_tree,
            fetch_source=lambda file_path, commit_sha: service.fetch_file_content(
                repository.owner,
                repository.name,
                file_path,
                commit_sha,
            ),
            progress_callback=_make_progress_callback(
                stage_callback,
                "repository_indexing",
            ),
        )
        if repository_tree and any(
            entry["path"] == "testimpact.json" and entry["type"] == "blob"
            for entry in repository_tree[0]
        ):
            try:
                manifest_text = service.fetch_file_content(
                    repository.owner,
                    repository.name,
                    "testimpact.json",
                    imported["head_commit"],
                )
                if manifest_text is not None:
                    manifest_value = json.loads(manifest_text)
                    if isinstance(manifest_value, dict):
                        component_manifest = manifest_value
                    else:
                        index_warnings.append(
                            "Component manifest ignored: testimpact.json must contain a JSON object"
                        )
                else:
                    index_warnings.append(
                        "Component manifest listed in the repository tree but could not be retrieved"
                    )
            except (GitHubServiceError, json.JSONDecodeError) as exc:
                detail = exc.detail if isinstance(exc, GitHubServiceError) else str(exc)
                index_warnings.append(f"Component manifest could not be loaded: {detail}")
    _emit_stage(
        stage_callback,
        "repository_indexing",
        "COMPLETED",
        progress=100,
        result={
            "files": [
                _serialize_parsed_artifact(artifact)
                for artifact in repository_sources
            ],
            "warnings": index_warnings,
        },
        warnings=index_warnings,
        metrics={
            "indexed_file_count": len(repository_sources),
            "duration_ms": _elapsed_ms(stage_started),
        },
    )

    stage_started = time.monotonic()
    _set_analysis_job_status(db, job, "ANALYZING_DEPENDENCIES")
    _emit_stage(stage_callback, "dependency_analysis", "RUNNING")
    if not imported["file_changes"]:
        dependency_result = None
        dependency_stage_result = {"status": "EMPTY_DIFF"}
    elif eligible_count:
        dependency_result = analyze_dependencies(
            processed_files,
            ast_files,
            parsed_sources=parsed_sources,
            repository_sources=repository_sources,
            index_warnings=index_warnings,
            head_commit=imported["head_commit"],
            component_manifest=component_manifest,
        )
        deleted_symbols = [
            {
                **symbol,
                "file_path": ast_file["file_path"],
                "node_id": f"{ast_file['file_path']}::{symbol['stable_id']}",
            }
            for ast_file in ast_files
            for symbol in ast_file.get("symbols", [])
            if symbol.get("change_type") == "deleted"
        ]
        if deleted_symbols and imported["base_commit"]:
            base_parsed_sources = [
                ParsedSourceArtifact(
                    file_path=artifact.file_path,
                    language=artifact.language,
                    commit_sha=imported["base_commit"],
                    parsed_source=artifact.base_parsed_source,
                    parse_status=(
                        "success" if artifact.base_parsed_source is not None else "source_missing"
                    ),
                    error=artifact.error,
                )
                for artifact in parsed_sources
                if artifact.base_parsed_source is not None
            ]
            base_repository_sources, base_index_warnings = build_repository_symbol_index(
                processed_files,
                head_commit=imported["base_commit"],
                fetch_tree=lambda: service.fetch_repository_tree(
                    repository.owner,
                    repository.name,
                    imported["base_commit"],
                ),
                fetch_source=lambda file_path, commit_sha: service.fetch_file_content(
                    repository.owner,
                    repository.name,
                    file_path,
                    commit_sha,
                ),
            )
            base_result = analyze_dependencies(
                processed_files,
                ast_files,
                parsed_sources=base_parsed_sources,
                repository_sources=base_repository_sources,
                index_warnings=base_index_warnings,
                head_commit=imported["base_commit"],
                component_manifest=component_manifest,
                include_deleted_files=True,
            )
            base_nodes = {
                node["id"]: node for node in base_result["dependency_nodes"]
            }
            deleted_impacts = []
            for symbol in deleted_symbols:
                node_id = symbol["node_id"]
                impact = base_result["impact_by_symbol"].get(node_id)
                if impact is None:
                    deleted_impacts.append(
                        {
                            "symbol": symbol,
                            "node": base_nodes.get(node_id),
                            "impact": None,
                            "direct_caller_ids": [],
                            "caller_nodes": [],
                            "relationships": [],
                        }
                    )
                    continue
                relevant_ids = set(impact["impacted_symbol_ids"]) | {node_id}
                deleted_impacts.append(
                    {
                        "symbol": symbol,
                        "node": base_nodes.get(node_id),
                        "impact": impact,
                        "direct_caller_ids": base_result["direct_callers"].get(node_id, []),
                        "caller_nodes": [
                            base_nodes[caller_id]
                            for caller_id in impact["impacted_symbol_ids"]
                            if caller_id in base_nodes
                        ],
                        "relationships": [
                            edge
                            for edge in base_result["dependency_edges"]
                            if edge["caller"] in relevant_ids and edge["callee"] in relevant_ids
                        ],
                    }
                )
            dependency_result["deleted_symbol_impacts"] = deleted_impacts
            dependency_result["warnings"] = list(dict.fromkeys([
                *dependency_result["warnings"],
                *base_result["warnings"],
            ]))
            dependency_result["status"] = (
                "PARTIALLY_COMPLETED"
                if dependency_result["warnings"] or dependency_result["unresolved_relationships"]
                else "COMPLETED"
            )
        dependency_stage_result = dependency_result
    else:
        dependency_result = {
            "status": "COMPLETED",
            "changed_symbols": [],
            "symbol_registry": [],
            "dependency_nodes": [],
            "dependency_edges": [],
            "direct_callers": {},
            "direct_callees": {},
            "transitive_relationships": {},
            "transitive_callers": {},
            "dependency_paths": [],
            "unresolved_relationships": [],
            "impact_by_symbol": {},
            "modules": [],
            "module_relationships": [],
            "components": [],
            "component_relationships": [],
            "containment_relationships": [],
            "graph_metrics": {
                "node_count": 0,
                "edge_count": 0,
                "resolved_relationship_count": 0,
                "ambiguous_relationship_count": 0,
                "unresolved_relationship_count": 0,
                "module_count": 0,
                "component_count": 0,
            },
            "deleted_symbol_impacts": [],
            "warnings": ["No AST-eligible files were found"],
            "limitations": [
                "Dynamic dispatch, reflection, runtime behavior, and unresolved references are not inferred."
            ],
        }
        dependency_stage_result = dependency_result
    if dependency_result is not None:
        warnings.extend(dependency_result["warnings"])
    _emit_stage(
        stage_callback,
        "dependency_analysis",
        "COMPLETED",
        progress=100,
        result=dependency_stage_result,
        warnings=dependency_result["warnings"] if dependency_result else [],
        errors=errors,
        metrics={
            "node_count": len(dependency_result["dependency_nodes"]) if dependency_result else 0,
            "edge_count": len(dependency_result["dependency_edges"]) if dependency_result else 0,
            "unresolved_relationship_count": len(
                dependency_result["unresolved_relationships"] if dependency_result else []
            ),
            "duration_ms": _elapsed_ms(stage_started),
        },
    )

    if not imported["file_changes"]:
        pipeline_status = "PARTIALLY_COMPLETED" if warnings else "EMPTY_DIFF"
    elif (
        ast_failures
        or (
            dependency_result is not None
            and (
                dependency_result["status"] != "COMPLETED"
                or dependency_result["unresolved_relationships"]
                or dependency_result["warnings"]
            )
        )
        or errors
        or warnings
    ):
        pipeline_status = "PARTIALLY_COMPLETED"
    else:
        pipeline_status = "COMPLETED"

    job.status = pipeline_status
    db.commit()

    result = {
        "repository": repository.full_name,
        "pr_number": pr_number,
        "analysis_job_id": job_id,
        "changed_files": [item["file_path"] for item in imported["file_changes"]],
        "processed_files": processed_files,
        "commits": [item["commit_sha"] for item in imported["commits"]],
        "status": pipeline_status,
        "base_commit": imported["base_commit"],
        "head_commit": imported["head_commit"],
        "classification_summary": classification_counts,
        "ast_analysis": {
            "analysis_job_id": job_id,
            "base_commit": imported["base_commit"],
            "head_commit": imported["head_commit"],
            "files": ast_files,
        },
        "dependency_analysis": dependency_result,
        "errors": errors,
        "warnings": warnings,
    }
    _emit_stage(
        stage_callback,
        "finalization",
        "COMPLETED",
        progress=100,
        result={
            "analysis_job_id": job_id,
            "status": pipeline_status,
            "classification_summary": classification_counts,
            "changed_file_count": len(imported["file_changes"]),
        },
        warnings=warnings,
        errors=errors,
        metrics={"duration_ms": _elapsed_ms(pipeline_started)},
    )
    return result


def _emit_stage(
    callback: Optional[Callable[[PipelineStageUpdate], None]],
    stage_key: str,
    stage_status: str,
    *,
    progress: int = 0,
    result: Optional[Dict[str, Any]] = None,
    warnings: Optional[List[str]] = None,
    errors: Optional[List[str]] = None,
    metrics: Optional[Dict[str, Any]] = None,
) -> None:
    if callback is None:
        return
    callback(
        PipelineStageUpdate(
            stage_key=stage_key,
            status=stage_status,
            progress=progress,
            result=result,
            warnings=warnings or [],
            errors=errors or [],
            metrics=metrics or {},
        )
    )


def _set_analysis_job_status(db: Session, job: GitHubAnalysisJob, status_value: str) -> None:
    job.status = status_value
    db.commit()


def _serialize_parsed_artifact(artifact: ParsedSourceArtifact) -> Dict[str, Any]:
    parsed_source = artifact.parsed_source
    return {
        "file_path": artifact.file_path,
        "language": artifact.language,
        "commit_sha": artifact.commit_sha,
        "parse_status": artifact.parse_status,
        "error": artifact.error,
        "symbols": parsed_source.symbols if parsed_source else [],
        "imports": parsed_source.imports if parsed_source else [],
        "calls": parsed_source.calls if parsed_source else [],
    }


def _progress_percent(completed: int, total: int) -> int:
    if total <= 0:
        return 100
    return min(100, max(0, round(completed * 100 / total)))


def _make_progress_callback(
    callback: Optional[Callable[[PipelineStageUpdate], None]],
    stage_key: str,
) -> Callable[[int, int], None]:
    last_progress = 0

    def report(completed: int, total: int) -> None:
        nonlocal last_progress
        progress = _progress_percent(completed, total)
        if progress < 100 and progress - last_progress >= 5:
            _emit_stage(
                callback,
                stage_key,
                "RUNNING",
                progress=progress,
            )
            last_progress = progress

    return report


def _elapsed_ms(started_at: float) -> int:
    return round((time.monotonic() - started_at) * 1000)


def _error_message(exc: Exception) -> str:
    if isinstance(exc, GitHubServiceError):
        return exc.detail
    return str(exc) or exc.__class__.__name__


def _get_changed_file_completeness_warnings(
    pull_request_data: Dict[str, Any],
    file_data: List[Dict[str, Any]],
    status_getter: Optional[Any],
) -> list[str]:
    warnings: list[str] = []
    actual = len(file_data)
    expected_value = pull_request_data.get("changed_files")
    expected: Optional[int] = None
    if isinstance(expected_value, int) and not isinstance(expected_value, bool) and expected_value >= 0:
        expected = expected_value

    if expected is not None and actual != expected:
        warnings.append(
            "GitHub changed-file retrieval is incomplete: "
            f"PR metadata reports {expected} changed files, "
            f"but {actual} were retrieved"
        )

    if callable(status_getter):
        status = status_getter()
        if isinstance(status, dict):
            capped = status.get("capped") is True
            complete = status.get("complete") is True
            if capped:
                warnings.append(
                    "GitHub changed-file retrieval reached the 300-file limit; "
                    "completeness cannot be guaranteed; the changed-file list is incomplete"
                )
            elif not complete:
                warnings.append(
                    "GitHub changed-file retrieval stopped before the result set was complete"
                )

    return list(dict.fromkeys(warnings))


def validate_pull_request_data(
    pull_request: Dict[str, Any],
    commits: List[Dict[str, Any]],
    files: List[Dict[str, Any]],
    expected_number: int,
    diff: str,
) -> Dict[str, Any]:
    try:
        if pull_request.get("number") != expected_number:
            raise ValueError("Pull request number did not match the request")
        base_data = pull_request.get("base")
        head_data = pull_request.get("head")
        if not isinstance(base_data, dict) or not isinstance(head_data, dict):
            raise ValueError("Pull request branch data is invalid")
        author_data = pull_request.get("user") or {}
        merged_at = _parse_github_datetime(pull_request.get("merged_at"), optional=True)
        state = pull_request["state"]
        pr_values = {
            "title": pull_request["title"],
            "description": pull_request.get("body"),
            "author": author_data.get("login") if isinstance(author_data, dict) else None,
            "status": "merged" if merged_at is not None else state,
            "base_branch": base_data["ref"],
            "head_branch": head_data["ref"],
            "created_at": _parse_github_datetime(pull_request.get("created_at")),
            "merged_at": merged_at,
            "diff": diff,
        }
        if state not in {"open", "closed"}:
            raise ValueError("Pull request status is invalid")
        if not isinstance(pr_values["title"], str) or not pr_values["title"]:
            raise ValueError("Pull request title is invalid")
        return {
            "pull_request": pr_values,
            "base_commit": _optional_commit_sha(base_data.get("sha"), "base"),
            "head_commit": _optional_commit_sha(head_data.get("sha"), "head"),
            "commits": [_validate_commit(commit) for commit in commits],
            "file_changes": _deduplicate_changed_files(
                [_validate_file(file) for file in files]
            ),
        }
    except (KeyError, TypeError, ValueError) as exc:
        raise GitHubServiceError(
            502,
            f"GitHub returned invalid pull request data: {exc}",
        ) from exc


def _validate_commit(commit: Dict[str, Any]) -> Dict[str, Any]:
    sha = commit.get("sha")
    details = commit.get("commit")
    if not isinstance(details, dict):
        raise ValueError("Commit details are invalid")
    author_data = details.get("author") or {}
    committer_data = details.get("committer") or {}
    user_data = commit.get("author") or {}
    timestamp = author_data.get("date") or committer_data.get("date")
    author_name = user_data.get("login") or author_data.get("name")
    message = details["message"]
    if not isinstance(sha, str) or not sha or not isinstance(message, str):
        raise ValueError("Commit SHA or message is invalid")
    return {
        "commit_sha": sha,
        "author": author_name if isinstance(author_name, str) else None,
        "message": message,
        "timestamp": _parse_github_datetime(timestamp),
    }


def _validate_file(file: Dict[str, Any]) -> Dict[str, Any]:
    filename = file["filename"]
    status_value = file["status"]
    status_map = {
        "added": "added",
        "modified": "modified",
        "removed": "deleted",
        "renamed": "renamed",
    }
    if not isinstance(filename, str) or not filename:
        raise ValueError("Changed file path is invalid")
    if status_value not in status_map:
        raise ValueError(f"Unknown changed file status '{status_value}'")
    additions = file.get("additions", 0)
    deletions = file.get("deletions", 0)
    if not isinstance(additions, int) or additions < 0 or not isinstance(deletions, int) or deletions < 0:
        raise ValueError("Changed file line counts are invalid")
    patch = file.get("patch")
    if patch is not None and not isinstance(patch, str):
        raise ValueError("Changed file patch is invalid")
    previous_filename = file.get("previous_filename")
    return {
        "file_path": _normalize_changed_file_path(filename),
        "previous_filename": (
            _normalize_changed_file_path(previous_filename)
            if isinstance(previous_filename, str) and previous_filename
            else None
        ),
        "change_type": status_map[status_value],
        "lines_added": additions,
        "lines_deleted": deletions,
        "patch": patch,
    }


def _normalize_changed_file_path(path: str) -> str:
    normalized = path.replace("\\", "/").strip()
    while normalized.startswith("./"):
        normalized = normalized[2:]
    normalized = posixpath.normpath(normalized)
    if normalized == ".":
        return ""
    return normalized.lstrip("/")


def _deduplicate_changed_files(files: Iterable[Dict[str, Any]]) -> list[Dict[str, Any]]:
    deduplicated: Dict[str, Dict[str, Any]] = {}
    change_priority = {
        "modified": 1,
        "added": 2,
        "deleted": 3,
        "renamed": 4,
    }

    for file_change in files:
        file_path = file_change["file_path"]
        if not file_path:
            raise ValueError("Changed file path is invalid")
        existing = deduplicated.get(file_path)
        if existing is None:
            deduplicated[file_path] = dict(file_change)
            continue

        existing_priority = change_priority.get(existing["change_type"], 0)
        incoming_priority = change_priority.get(file_change["change_type"], 0)
        if incoming_priority > existing_priority:
            existing["change_type"] = file_change["change_type"]
        if not existing["previous_filename"] and file_change["previous_filename"]:
            existing["previous_filename"] = file_change["previous_filename"]
        existing["lines_added"] = max(
            existing["lines_added"],
            file_change["lines_added"],
        )
        existing["lines_deleted"] = max(
            existing["lines_deleted"],
            file_change["lines_deleted"],
        )
        if not existing["patch"] and file_change["patch"]:
            existing["patch"] = file_change["patch"]

    return [deduplicated[path] for path in deduplicated]


def _parse_github_datetime(value: Any, optional: bool = False) -> Optional[datetime]:
    if value is None and optional:
        return None
    if not isinstance(value, str) or not value:
        raise ValueError("GitHub timestamp is missing or invalid")
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _optional_commit_sha(value: Any, commit_name: str) -> Optional[str]:
    if value is None:
        return None
    if not isinstance(value, str) or not value:
        raise ValueError(f"Pull request {commit_name} commit SHA is invalid")
    return value
