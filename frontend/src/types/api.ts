export interface HealthResponse {
  status: string;
  application: string;
}

export interface SystemCapabilitiesResponse {
  rag_available: boolean;
  llm_explanations_available: boolean;
}

export interface ProjectOverviewItem {
  id: number;
  name: string;
  description: string | null;
  created_at: string;
  module_count: number;
  test_case_count: number;
  defect_count: number;
  change_request_count: number;
}

export interface DistributionItem {
  label: string;
  count: number;
}

export interface AnalysisRunSummaryResponse {
  id: number;
  change_request_id: number | null;
  change_request_title: string | null;
  project_id: number | null;
  project_name: string | null;
  status: string;
  total_recommendations: number;
  created_at: string;
  completed_at: string | null;
}

export interface AnalysisRunListResponse {
  total: number;
  limit: number;
  offset: number;
  items: AnalysisRunSummaryResponse[];
}

export interface DashboardSummaryResponse {
  total_projects: number;
  total_modules: number;
  total_test_cases: number;
  total_defects: number;
  total_change_requests: number;
  total_analysis_runs: number;
  projects_overview: ProjectOverviewItem[];
  impact_level_distribution: DistributionItem[];
  execution_status_distribution: DistributionItem[];
  recent_analysis_runs: AnalysisRunSummaryResponse[];
}

export interface Project {
  id: number;
  name: string;
  description: string | null;
  created_at: string;
}

export interface ProjectCreate {
  name: string;
  description?: string | null;
}

export interface ProjectUpdate {
  name?: string;
  description?: string | null;
}

export interface ModuleItem {
  id: number;
  project_id: number;
  name: string;
  description: string | null;
}

export interface ModuleCreate {
  name: string;
  description?: string | null;
}

export interface ModuleUpdate {
  name?: string;
  description?: string | null;
}

export interface TestCase {
  id: number;
  project_id: number;
  title: string;
  steps: string;
  expected_result: string;
  priority: string;
  module_ids: number[];
}

export interface TestCaseCreate {
  project_id: number;
  title: string;
  steps: string;
  expected_result: string;
  priority: string;
  module_ids: number[];
}

export interface TestCaseUpdate {
  title?: string;
  steps?: string;
  expected_result?: string;
  priority?: string;
  module_ids?: number[];
}

export interface Defect {
  id: number;
  project_id: number;
  module_id: number;
  title: string;
  description: string;
  resolution_notes: string | null;
  severity: string;
  created_at: string;
}

export interface DefectCreate {
  project_id: number;
  module_id: number;
  title: string;
  description: string;
  resolution_notes?: string | null;
  severity: string;
}

export interface DefectUpdate {
  title?: string;
  description?: string;
  resolution_notes?: string | null;
  severity?: string;
}

export type ExecutionStatus = 'passed' | 'failed' | 'blocked';

export interface TestExecution {
  id: number;
  test_case_id: number;
  status: ExecutionStatus | string;
  build_version: string | null;
  executed_at: string;
}

export interface TestExecutionCreate {
  test_case_id: number;
  status: ExecutionStatus;
  build_version?: string | null;
}

export interface ChangeRequest {
  id: number;
  project_id: number;
  title: string;
  description: string;
  status: string;
  module_ids: number[];
  created_at: string;
}

export interface ChangeRequestCreate {
  project_id: number;
  title: string;
  description: string;
  status?: string;
  module_ids: number[];
}

export interface ChangeRequestUpdate {
  title?: string;
  description?: string;
  status?: string;
  module_ids?: number[];
}

export interface SupportingEvidence {
  source_type: string;
  source_id: number;
  title: string;
  retrieval_rank?: number | null;
  distance?: number | null;
  module_id?: number | null;
  module_name?: string | null;
}

export type ReviewStatus = 'pending' | 'accepted' | 'rejected';

export interface Recommendation {
  id: number;
  test_case_id: number;
  test_case_title: string;
  rank: number;
  score: number;
  impact_level: string;
  reason: string;
  score_breakdown: Record<string, number>;
  supporting_evidence: SupportingEvidence[];
  review_status: ReviewStatus | string;
}

export interface AnalysisResponse {
  analysis_run_id: number;
  change_request_id: number;
  project_id: number;
  status: string;
  total_recommendations: number;
  recommendations: Recommendation[];
}

export interface AnalysisRunDetail {
  id: number;
  change_request_id: number | null;
  status: string;
  created_at: string;
  completed_at: string | null;
  total_recommendations: number;
  recommendations: Recommendation[];
}

export interface EvidenceReference {
  source_type: string;
  source_id: number;
}

export interface RecommendationExplanation {
  recommendation_id: number;
  test_case_id: number;
  explanation: string;
  evidence_refs: EvidenceReference[];
}

export interface AnalysisExplanation {
  analysis_run_id: number;
  model_name: string;
  overall_summary: string;
  risk_observations: string[];
  recommendations: RecommendationExplanation[];
  limitations: string[];
  created_at: string;
}

export interface IndexResponse {
  project_id: number;
  total_indexed: number;
  test_cases_indexed: number;
  defects_indexed: number;
  test_executions_indexed: number;
  status: string;
}

export interface RepositoryCreate {
  owner: string;
  name: string;
  url: string;
  default_branch: string;
  provider: 'github_cloud' | 'github_enterprise';
}

export interface Repository {
  id: number;
  name: string;
  owner: string;
  full_name: string;
  url: string;
  default_branch: string;
  provider: string;
  created_at: string;
}

export interface GitHubConnectionResponse {
  connected: boolean;
  login: string;
  provider: string;
}

export interface AnalyzePullRequestRequest {
  repository: string;
  pr_number: number;
}

export interface AnalysisJobAcceptedResponse {
  job_id: string;
  status: 'QUEUED';
  repository_id: number;
  repository: string;
  pr_number: number;
  status_url: string;
  results_url: string;
}

export type AnalysisJobStatus =
  | 'QUEUED'
  | 'RUNNING'
  | 'COMPLETED'
  | 'PARTIALLY_COMPLETED'
  | 'FAILED'
  | 'EMPTY_DIFF';

export interface AnalysisStageStatusResponse {
  stage_key: string;
  status: string;
  progress: number;
  warnings: string[];
  errors: string[];
  metrics: Record<string, unknown>;
  result_available: boolean;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
}

export interface AnalysisJobStatusResponse {
  job_id: string;
  repository_id: number;
  repository: string;
  pr_number: number;
  analysis_job_id: string | null;
  status: AnalysisJobStatus;
  current_stage: string | null;
  progress: number;
  warnings: string[];
  errors: string[];
  metrics: Record<string, unknown>;
  attempt_count: number;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  stages: AnalysisStageStatusResponse[];
}

export interface AnalysisJobResultsResponse {
  job_id: string;
  status: AnalysisJobStatus;
  current_stage: string | null;
  progress: number;
  analysis: GitHubPRAnalysisResult | null;
  stages: Record<string, Record<string, unknown> | null>;
}

export interface GitHubPRAnalysisResult {
  repository: string;
  pr_number: number;
  analysis_job_id: string;
  changed_files: string[];
  processed_files: ProcessedFileResult[];
  commits: string[];
  status: AnalysisJobStatus;
  base_commit: string | null;
  head_commit: string | null;
  classification_summary: Record<string, number>;
  ast_analysis: {
    analysis_job_id: string;
    base_commit: string | null;
    head_commit: string | null;
    files: ASTFileAnalysisResult[];
  };
  dependency_analysis: DependencyAnalysisResult | null;
  errors: string[];
  warnings: string[];
}

export interface ProcessedFileResult {
  file_path: string;
  file_name: string;
  file_extension: string;
  previous_filename: string | null;
  change_type: string;
  additions: number;
  deletions: number;
  patch: string | null;
  language: string | null;
  classification: string;
  is_ast_eligible: boolean;
  is_excluded: boolean;
  exclusion_reason: string | null;
}

export interface ASTSymbolChange {
  name: string;
  type: 'function' | 'class' | 'interface' | 'method';
  stable_id: string;
  change_type: 'added' | 'modified' | 'deleted';
  start_line: number;
  end_line: number;
  parameters: string[];
}

export interface ASTFileAnalysisResult {
  file_path: string;
  previous_filename: string | null;
  language: string | null;
  change_type: string;
  parse_status: 'success' | 'syntax_error' | 'source_missing' | 'skipped' | 'error';
  symbols: ASTSymbolChange[];
  imports: Array<{
    module: string;
    statement: string;
    change_type: 'added' | 'modified' | 'deleted' | 'unchanged';
    start_line: number;
  }>;
  error: string | null;
}

export interface DependencyNode {
  id: string;
  file_path: string;
  name: string;
  type: 'function' | 'class' | 'interface' | 'method';
  stable_id: string;
  start_line: number;
  end_line: number;
  parameters: string[];
  language: string;
  module_id: string | null;
  module_path: string | null;
  component_id: string | null;
  component_name: string | null;
}

export interface DependencyEdge {
  id: string;
  caller: string;
  callee: string;
  kind: 'call';
  confidence: 'HIGH' | 'MEDIUM' | 'LOW';
  resolution_method: string;
  evidence: {
    source_symbol: string | null;
    target_symbol: string | null;
    file_path: string;
    target_file_path: string | null;
    start_line: number;
    statement: string;
    import_statement: string | null;
  };
}

export interface DependencyImpactMetrics {
  direct_caller_count: number;
  direct_callee_count: number;
  impacted_symbol_ids: string[];
  impacted_symbol_count: number;
  impacted_files: string[];
  impacted_file_count: number;
  impacted_class_ids: string[];
  impacted_class_count: number;
  impacted_module_ids: string[];
  impacted_module_count: number;
  impacted_component_ids: string[];
  impacted_component_count: number;
  impact_depth: number;
  depth_by_symbol: Record<string, number>;
  breadth_by_depth: Record<string, number>;
  forward_dependency_count: number;
  impact_radius: number;
}

export interface DependencyAnalysisResult {
  status: 'COMPLETED' | 'PARTIALLY_COMPLETED' | 'FAILED';
  changed_symbols: Array<{
    file_path: string;
    name: string;
    type: 'function' | 'class' | 'interface' | 'method';
    stable_id: string;
    change_type: 'added' | 'modified' | 'deleted';
    node_id: string;
  }>;
  symbol_registry: DependencyNode[];
  dependency_nodes: DependencyNode[];
  dependency_edges: DependencyEdge[];
  direct_callers: Record<string, string[]>;
  direct_callees: Record<string, string[]>;
  transitive_relationships: Record<string, string[]>;
  transitive_callers: Record<string, string[]>;
  dependency_paths: Array<{ from: string; to: string; path: string[] }>;
  unresolved_relationships: Array<{
    file_path: string;
    from: string | null;
    target: string;
    reason: string;
    statement: string;
    start_line: number;
    candidate_ids: string[];
    resolution_attempts: string[];
    confidence: 'AMBIGUOUS' | 'UNRESOLVED';
  }>;
  impact_by_symbol: Record<string, DependencyImpactMetrics>;
  modules: Array<{ id: string; path: string; name: string; symbol_ids: string[] }>;
  module_relationships: Array<{
    source: string;
    target: string;
    relationship_type: 'DEPENDS_ON';
    edge_count: number;
    evidence_edge_ids: string[];
  }>;
  components: Array<{ id: string; name: string; symbol_ids: string[] }>;
  component_relationships: Array<{
    source: string;
    target: string;
    relationship_type: 'DEPENDS_ON';
    edge_count: number;
    evidence_edge_ids: string[];
  }>;
  containment_relationships: Array<{
    source: string;
    source_type: string;
    target: string;
    target_type: string;
    relationship_type: 'CONTAINS';
  }>;
  graph_metrics: {
    node_count: number;
    edge_count: number;
    resolved_relationship_count: number;
    ambiguous_relationship_count: number;
    unresolved_relationship_count: number;
    module_count: number;
    component_count: number;
  };
  deleted_symbol_impacts: Array<{
    symbol: ASTSymbolChange & { file_path: string; node_id: string };
    node: DependencyNode | null;
    impact: DependencyImpactMetrics | null;
    direct_caller_ids: string[];
    caller_nodes: DependencyNode[];
    relationships: DependencyEdge[];
  }>;
  warnings: string[];
  limitations: string[];
}

export interface DependencyTraversalResult {
  job_id: string;
  symbol_id: string;
  direction: 'callers' | 'callees';
  max_depth: number;
  depth_by_symbol: Record<string, number>;
  nodes: DependencyNode[];
  relationships: DependencyEdge[];
}

export interface DependencyRelationshipGroup {
  source: string;
  target: string;
  relationship_type: 'DEPENDS_ON';
  edge_count: number;
  evidence_edge_ids: string[];
}

export interface DependencyModulesResult {
  modules: Array<{ id: string; path: string; name: string; symbol_ids: string[] }>;
  relationships: DependencyRelationshipGroup[];
}

export interface DependencyComponentsResult {
  components: Array<{ id: string; name: string; symbol_ids: string[] }>;
  relationships: DependencyRelationshipGroup[];
}

export interface ImportedChangedFile {
  file_path: string;
  previous_filename: string | null;
  change_type: string;
  lines_added: number;
  lines_deleted: number;
}

export interface ImportedPullRequest {
  pr_number: number;
  title: string;
  description: string | null;
  author: string | null;
  status: string;
  base_branch: string;
  head_branch: string;
  created_at: string;
  merged_at: string | null;
  diff: string;
  changed_files: ImportedChangedFile[];
  commits: string[];
}

