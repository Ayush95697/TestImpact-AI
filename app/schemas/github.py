from datetime import datetime
from typing import Any, Literal, Optional
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, field_validator, model_validator


class RepositoryCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    owner: str = Field(..., min_length=1, max_length=120)
    url: HttpUrl
    default_branch: str = Field(..., min_length=1, max_length=255)
    provider: Literal["github_cloud", "github_enterprise"]

    @field_validator("name", "owner", "default_branch")
    @classmethod
    def strip_required_text(cls, value: str) -> str:
        trimmed = value.strip()
        if not trimmed:
            raise ValueError("Field must not be blank")
        return trimmed

    @model_validator(mode="after")
    def validate_repository_url(self) -> "RepositoryCreate":
        parsed = urlparse(str(self.url))
        if parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError("Repository URL must not contain credentials, query, or fragment")
        path_parts = [part for part in parsed.path.strip("/").split("/") if part]
        if len(path_parts) != 2:
            raise ValueError("Repository URL path must contain owner and repository name")
        if path_parts[0].casefold() != self.owner.casefold():
            raise ValueError("Repository URL path must match the supplied owner")
        if path_parts[-1].removesuffix(".git").casefold() != self.name.casefold():
            raise ValueError("Repository URL path must match the supplied repository name")
        is_github_cloud = parsed.hostname == "github.com"
        if (self.provider == "github_cloud") != is_github_cloud:
            raise ValueError("Provider must match the GitHub host in the repository URL")
        return self


class RepositoryResponse(BaseModel):
    id: int
    name: str
    owner: str
    full_name: str
    url: str
    default_branch: str
    provider: str
    created_at: datetime
    model_config = ConfigDict(from_attributes=True)


class AnalyzePRRequest(BaseModel):
    repository: str = Field(..., min_length=1, description="Registered repository name or owner/name")
    pr_number: int = Field(..., gt=0)

    @field_validator("repository")
    @classmethod
    def strip_repository(cls, value: str) -> str:
        trimmed = value.strip()
        if not trimmed:
            raise ValueError("Repository must not be blank")
        return trimmed


class FileChangeResponse(BaseModel):
    file_path: str
    previous_filename: Optional[str] = None
    change_type: str
    lines_added: int
    lines_deleted: int


class ProcessedFileResponse(BaseModel):
    file_path: str
    file_name: str
    file_extension: str
    previous_filename: Optional[str] = None
    change_type: str
    additions: int
    deletions: int
    patch: Optional[str] = None
    language: Optional[str] = None
    classification: str
    is_ast_eligible: bool
    is_excluded: bool
    exclusion_reason: Optional[str] = None


class ASTSymbolResponse(BaseModel):
    name: str
    type: Literal["function", "class", "interface", "method"]
    stable_id: str
    change_type: Literal["added", "modified", "deleted"]
    start_line: int
    end_line: int
    parameters: list[str] = Field(default_factory=list)


class ASTImportResponse(BaseModel):
    module: str
    statement: str
    change_type: Literal["added", "modified", "deleted", "unchanged"]
    start_line: int


class ASTFileAnalysisResponse(BaseModel):
    file_path: str
    previous_filename: Optional[str] = None
    language: Optional[str] = None
    change_type: str
    parse_status: Literal["success", "syntax_error", "source_missing", "skipped", "error"]
    symbols: list[ASTSymbolResponse] = Field(default_factory=list)
    imports: list[ASTImportResponse] = Field(default_factory=list)
    error: Optional[str] = None


class PullRequestASTAnalysisResponse(BaseModel):
    analysis_job_id: str
    base_commit: Optional[str] = None
    head_commit: Optional[str] = None
    files: list[ASTFileAnalysisResponse] = Field(default_factory=list)


class DependencyNodeResponse(BaseModel):
    id: str
    file_path: str
    name: str
    type: Literal["function", "class", "interface", "method"]
    stable_id: str
    start_line: int
    end_line: int
    parameters: list[str] = Field(default_factory=list)
    language: str
    module_id: Optional[str] = None
    module_path: Optional[str] = None
    component_id: Optional[str] = None
    component_name: Optional[str] = None


class DependencyEvidenceResponse(BaseModel):
    file_path: str
    target_file_path: Optional[str] = None
    source_symbol: Optional[str] = None
    target_symbol: Optional[str] = None
    start_line: int
    statement: str
    import_statement: Optional[str] = None


class DependencyEdgeResponse(BaseModel):
    id: str = ""
    caller: str
    callee: str
    kind: Literal["call"]
    confidence: Literal["HIGH", "MEDIUM", "LOW"] = "LOW"
    resolution_method: str = "legacy_unclassified"
    evidence: DependencyEvidenceResponse


class UnresolvedRelationshipResponse(BaseModel):
    file_path: str
    from_: Optional[str] = Field(default=None, alias="from")
    target: str
    reason: str
    statement: str
    start_line: int
    candidate_ids: list[str] = Field(default_factory=list)
    resolution_attempts: list[str] = Field(default_factory=list)
    confidence: Literal["AMBIGUOUS", "UNRESOLVED"] = "UNRESOLVED"
    model_config = ConfigDict(populate_by_name=True)


class DependencyPathResponse(BaseModel):
    from_: str = Field(alias="from")
    to: str
    path: list[str]


class DependencyChangedSymbolResponse(BaseModel):
    file_path: str
    name: str
    type: Literal["function", "class", "interface", "method"]
    stable_id: str
    change_type: Literal["added", "modified", "deleted"]
    node_id: str


class DependencyAnalysisResponse(BaseModel):
    status: Literal["COMPLETED", "PARTIALLY_COMPLETED", "FAILED"]
    changed_symbols: list[DependencyChangedSymbolResponse] = Field(default_factory=list)
    symbol_registry: list[DependencyNodeResponse] = Field(default_factory=list)
    dependency_nodes: list[DependencyNodeResponse] = Field(default_factory=list)
    dependency_edges: list[DependencyEdgeResponse] = Field(default_factory=list)
    direct_callers: dict[str, list[str]] = Field(default_factory=dict)
    direct_callees: dict[str, list[str]] = Field(default_factory=dict)
    transitive_relationships: dict[str, list[str]] = Field(default_factory=dict)
    transitive_callers: dict[str, list[str]] = Field(default_factory=dict)
    dependency_paths: list[DependencyPathResponse] = Field(default_factory=list)
    unresolved_relationships: list[UnresolvedRelationshipResponse] = Field(default_factory=list)
    impact_by_symbol: dict[str, dict[str, Any]] = Field(default_factory=dict)
    modules: list[dict[str, Any]] = Field(default_factory=list)
    module_relationships: list[dict[str, Any]] = Field(default_factory=list)
    components: list[dict[str, Any]] = Field(default_factory=list)
    component_relationships: list[dict[str, Any]] = Field(default_factory=list)
    containment_relationships: list[dict[str, Any]] = Field(default_factory=list)
    graph_metrics: dict[str, Any] = Field(default_factory=dict)
    deleted_symbol_impacts: list[dict[str, Any]] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)


class PullRequestResponse(BaseModel):
    pr_number: int
    title: str
    description: Optional[str] = None
    author: Optional[str] = None
    status: str
    base_branch: str
    head_branch: str
    created_at: datetime
    merged_at: Optional[datetime] = None
    diff: str
    changed_files: list[FileChangeResponse]
    processed_files: list[ProcessedFileResponse] = Field(default_factory=list)
    commits: list[str]


class AnalyzePRResponse(BaseModel):
    repository: str
    pr_number: int
    analysis_job_id: str
    changed_files: list[str]
    processed_files: list[ProcessedFileResponse] = Field(default_factory=list)
    commits: list[str]
    status: Literal[
        "READY_FOR_AST_ANALYSIS",
        "IMPORTED",
        "PROCESSING_DIFF",
        "CLASSIFYING_FILES",
        "ANALYZING_AST",
        "ANALYZING_DEPENDENCIES",
        "COMPLETED",
        "PARTIALLY_COMPLETED",
        "FAILED",
        "EMPTY_DIFF",
    ]
    ast_analysis: Optional[PullRequestASTAnalysisResponse] = None
    base_commit: Optional[str] = None
    head_commit: Optional[str] = None
    classification_summary: dict[str, int] = Field(default_factory=dict)
    dependency_analysis: Optional[DependencyAnalysisResponse] = None
    errors: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class AnalysisJobAcceptedResponse(BaseModel):
    job_id: str
    status: Literal["QUEUED"]
    repository_id: int
    repository: str
    pr_number: int
    status_url: str
    results_url: str


class AnalysisStageStatusResponse(BaseModel):
    stage_key: str
    status: str
    progress: int
    warnings: list[str] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
    metrics: dict[str, Any] = Field(default_factory=dict)
    result_available: bool
    created_at: datetime
    started_at: Optional[datetime] = None
    finished_at: Optional[datetime] = None


class AnalysisJobStatusResponse(BaseModel):
    job_id: str
    repository_id: int
    repository: str
    pr_number: int
    analysis_job_id: Optional[str] = None
    status: Literal[
        "QUEUED",
        "RUNNING",
        "COMPLETED",
        "PARTIALLY_COMPLETED",
        "FAILED",
        "EMPTY_DIFF",
    ]
    current_stage: Optional[str] = None
    progress: int
    warnings: list[str] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
    metrics: dict[str, Any] = Field(default_factory=dict)
    attempt_count: int
    created_at: datetime
    started_at: Optional[datetime] = None
    finished_at: Optional[datetime] = None
    stages: list[AnalysisStageStatusResponse] = Field(default_factory=list)


class AnalysisJobResultsResponse(BaseModel):
    job_id: str
    status: str
    current_stage: Optional[str] = None
    progress: int
    analysis: Optional[dict[str, Any]] = None
    stages: dict[str, Optional[dict[str, Any]]] = Field(default_factory=dict)


class GitHubConnectionResponse(BaseModel):
    connected: bool
    login: str
    provider: str
