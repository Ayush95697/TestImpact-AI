import React, { FormEvent, useEffect, useMemo, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
  AlertCircle,
  CheckCircle2,
  Circle,
  ExternalLink,
  Github,
  Loader2,
  RefreshCw,
  Search,
  ShieldCheck,
  Trash2,
} from 'lucide-react';
import { ApiError } from '../services/api';
import { githubService } from '../services/githubService';
import { systemService } from '../services/systemService';
import { useToast } from '../contexts/ToastContext';
import { ConfirmModal } from '../components/common/ConfirmModal';
import { EmptyState, ErrorState, LoadingSkeleton } from '../components/common/StateViews';
import { DependencyGraph } from '../components/github/DependencyGraph';
import { formatDateTime } from '../utils/formatters';
import type {
  AnalysisJobStatus,
  AnalysisJobStatusResponse,
  GitHubPRAnalysisResult,
  ImportedPullRequest,
  Repository,
  RepositoryCreate,
} from '../types/api';

const ACTIVE_JOB_STORAGE_KEY = 'testimpact-ai.active-github-analysis-job';
const TERMINAL_JOB_STATUSES: AnalysisJobStatus[] = [
  'COMPLETED',
  'PARTIALLY_COMPLETED',
  'FAILED',
  'EMPTY_DIFF',
];

const ANALYSIS_STAGES = [
  { key: 'pr_import', label: 'Pull request import', detail: 'Fetch and persist PR data from GitHub' },
  { key: 'file_classification', label: 'File classification', detail: 'Classify changed files and parsing eligibility' },
  { key: 'ast_analysis', label: 'AST analysis', detail: 'Compare symbols and imports between base and head' },
  { key: 'repository_indexing', label: 'Repository indexing', detail: 'Parse bounded unchanged source files' },
  { key: 'dependency_analysis', label: 'Dependency analysis', detail: 'Resolve calls and build the dependency graph' },
  { key: 'finalization', label: 'Finalization', detail: 'Persist and publish the completed analysis' },
] as const;

const stageLabel = (key: string) =>
  ANALYSIS_STAGES.find((stage) => stage.key === key)?.label ?? key.replace(/_/g, ' ');

interface FormErrors {
  owner?: string;
  name?: string;
  url?: string;
  default_branch?: string;
  provider?: string;
  repository?: string;
  pr_number?: string;
}

export const GitHubIntegrationPage: React.FC = () => {
  const queryClient = useQueryClient();
  const toast = useToast();
  const [formErrors, setFormErrors] = useState<FormErrors>({});
  const [selectedRepository, setSelectedRepository] = useState('');
  const [deleteTarget, setDeleteTarget] = useState<Repository | null>(null);
  const [prNumber, setPrNumber] = useState('');
  const [analysisError, setAnalysisError] = useState<string | null>(null);
  const [fileFilter, setFileFilter] = useState('');
  const [activeJobId, setActiveJobId] = useState<string | null>(
    () => window.localStorage.getItem(ACTIVE_JOB_STORAGE_KEY)
  );
  const [registration, setRegistration] = useState<RepositoryCreate>({
    owner: '',
    name: '',
    url: '',
    default_branch: 'main',
    provider: 'github_cloud',
  });

  const updateActiveJobId = (jobId: string | null) => {
    setActiveJobId(jobId);
    if (jobId) {
      window.localStorage.setItem(ACTIVE_JOB_STORAGE_KEY, jobId);
    } else {
      window.localStorage.removeItem(ACTIVE_JOB_STORAGE_KEY);
    }
  };

  const healthQuery = useQuery({
    queryKey: ['github', 'health'],
    queryFn: systemService.getHealth,
    retry: 1,
  });

  const connectionQuery = useQuery({
    queryKey: ['github', 'connection', selectedRepository || null],
    queryFn: () => githubService.checkConnection(selectedRepository || undefined),
    enabled: healthQuery.isSuccess,
    retry: false,
  });

  const repositoriesQuery = useQuery({
    queryKey: ['github', 'repositories'],
    queryFn: githubService.listRepositories,
  });

  const repositories = repositoriesQuery.data ?? [];
  const jobStatusQuery = useQuery({
    queryKey: ['github', 'analysis-job', activeJobId],
    queryFn: () => githubService.getAnalysisJobStatus(activeJobId!),
    enabled: Boolean(activeJobId),
    refetchInterval: (query) => {
      const currentStatus = query.state.data?.status;
      return currentStatus && TERMINAL_JOB_STATUSES.includes(currentStatus) ? false : 1500;
    },
    refetchIntervalInBackground: true,
    refetchOnWindowFocus: true,
  });
  const jobStatus = jobStatusQuery.data;
  const isAnalysisActive = jobStatus?.status === 'QUEUED' || jobStatus?.status === 'RUNNING';
  const availableStageCount =
    jobStatus?.stages.filter((stage) => stage.result_available).length ?? 0;

  const jobResultsQuery = useQuery({
    queryKey: ['github', 'analysis-job-results', activeJobId],
    queryFn: () => githubService.getAnalysisJobResults(activeJobId!),
    enabled: Boolean(activeJobId && availableStageCount > 0),
  });

  useEffect(() => {
    if (activeJobId && availableStageCount > 0) {
      void queryClient.invalidateQueries({
        queryKey: ['github', 'analysis-job-results', activeJobId],
      });
    }
  }, [activeJobId, availableStageCount, queryClient]);

  const importStage = jobStatus?.stages.find((stage) => stage.stage_key === 'pr_import');
  const importedPullRequestQuery = useQuery({
    queryKey: [
      'github',
      'imported-pull-request',
      jobStatus?.repository_id,
      jobStatus?.pr_number,
    ],
    queryFn: () =>
      githubService.getImportedPullRequest(jobStatus!.repository_id, jobStatus!.pr_number),
    enabled: Boolean(
      jobStatus?.repository_id &&
        jobStatus.pr_number &&
        importStage?.status === 'COMPLETED'
    ),
    staleTime: Infinity,
  });
  const importedPullRequest: ImportedPullRequest | null =
    importedPullRequestQuery.data ?? null;
  const analysis: GitHubPRAnalysisResult | null =
    jobResultsQuery.data?.analysis ?? null;

  const registerMutation = useMutation({
    mutationFn: githubService.createRepository,
    onSuccess: (repository) => {
      queryClient.invalidateQueries({ queryKey: ['github', 'repositories'] });
      setSelectedRepository(repository.full_name);
      setRegistration({ owner: '', name: '', url: '', default_branch: 'main', provider: 'github_cloud' });
      setFormErrors({});
      toast.success('Repository registered', `${repository.full_name} is ready for analysis.`);
    },
    onError: (error) => {
      toast.error(
        'Could not register repository',
        error instanceof ApiError ? error.message : 'Registration failed.'
      );
    },
  });

  const deleteMutation = useMutation({
    mutationFn: (repository: Repository) => githubService.deleteRepository(repository.id),
    onSuccess: (_, repository) => {
      queryClient.invalidateQueries({ queryKey: ['github', 'repositories'] });
      queryClient.invalidateQueries({ queryKey: ['github', 'connection'] });
      if (selectedRepository === repository.full_name) {
        setSelectedRepository('');
        setPrNumber('');
        setAnalysisError(null);
      }
      if (activeJobId) {
        const activeJob = queryClient.getQueryData<AnalysisJobStatusResponse>([
          'github',
          'analysis-job',
          activeJobId,
        ]);
        if (activeJob?.repository_id === repository.id) {
          updateActiveJobId(null);
        }
      }
      setFileFilter('');
      setDeleteTarget(null);
      toast.success('Repository deleted', `${repository.full_name} was removed from TestImpact AI.`);
    },
    onError: (error) => {
      toast.error(
        'Could not delete repository',
        error instanceof ApiError ? error.message : 'Deletion failed.'
      );
    },
  });

  const analyzeMutation = useMutation({
    mutationFn: githubService.analyzePullRequest,
    onSuccess: (result) => {
      updateActiveJobId(result.job_id);
      setAnalysisError(null);
      setFileFilter('');
      toast.info('Analysis queued', `${result.repository} PR #${result.pr_number} is queued for processing.`);
    },
    onError: (error) => {
      setAnalysisError(error instanceof ApiError ? error.message : 'Pull request analysis failed.');
    },
  });

  const validateRegistration = (): FormErrors => {
    const errors: FormErrors = {};
    const owner = registration.owner.trim();
    const name = registration.name.trim();
    const url = registration.url.trim();
    if (!owner) errors.owner = 'Owner is required.';
    if (!name) errors.name = 'Repository name is required.';
    if (!url) {
      errors.url = 'Repository URL is required.';
    } else {
      try {
        const parsed = new URL(url);
        if (!/^https?:$/.test(parsed.protocol)) errors.url = 'Use an HTTP or HTTPS URL.';
        if (parsed.username || parsed.password || parsed.search || parsed.hash) {
          errors.url = 'Do not include credentials, query parameters, or fragments.';
        }
      } catch {
        errors.url = 'Enter a valid repository URL.';
      }
    }
    if (!registration.default_branch.trim()) errors.default_branch = 'Default branch is required.';
    return errors;
  };

  const submitRegistration = (event: FormEvent) => {
    event.preventDefault();
    const errors = validateRegistration();
    setFormErrors(errors);
    if (Object.keys(errors).length) return;
    registerMutation.mutate({
      ...registration,
      owner: registration.owner.trim(),
      name: registration.name.trim(),
      url: registration.url.trim(),
      default_branch: registration.default_branch.trim(),
    });
  };

  const submitAnalysis = (event: FormEvent) => {
    event.preventDefault();
    const errors: FormErrors = {};
    if (!selectedRepository) errors.repository = 'Select a registered repository.';
    const pr = Number(prNumber);
    if (!prNumber.trim()) {
      errors.pr_number = 'Pull request number is required.';
    } else if (!Number.isInteger(pr) || pr <= 0) {
      errors.pr_number = 'Enter a positive integer.';
    }
    setFormErrors(errors);
    setAnalysisError(null);
    if (Object.keys(errors).length) return;
    analyzeMutation.mutate({ repository: selectedRepository, pr_number: pr });
  };

  const healthStatus = healthQuery.isLoading
    ? 'Checking'
    : healthQuery.isSuccess
      ? 'Connected'
      : 'Unavailable';

  const connectionStatus = connectionQuery.isLoading
    ? 'Checking'
    : connectionQuery.isSuccess
      ? 'Connected'
      : 'Unavailable';

  return (
    <div className="space-y-6">
      <div>
        <h2 className="font-heading text-xl font-bold text-app-text">Repository & Pull Request Analysis</h2>
        <p className="mt-1 max-w-3xl text-sm text-app-text-secondary">
          Register a GitHub repository, verify backend access, and import real pull request data for impact analysis.
        </p>
      </div>

      <section className="surface-card p-5" aria-labelledby="backend-status-heading">
        <div className="flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between">
          <div>
            <h3 id="backend-status-heading" className="text-sm font-bold text-app-text">Backend connection</h3>
            <p className="mt-1 text-xs text-app-text-secondary">FastAPI health does not verify GitHub credentials.</p>
          </div>
          <div className="flex flex-wrap gap-2">
            <StatusIndicator label="Backend API" status={healthStatus} />
            <StatusIndicator label="GitHub auth" status={connectionStatus} />
          </div>
        </div>
        {connectionQuery.isSuccess && (
          <p className="mt-3 text-xs text-app-text-secondary">
            Connected as <span className="font-mono text-app-text">{connectionQuery.data.login}</span>
          </p>
        )}
        {(healthQuery.isError || connectionQuery.isError) && (
          <p className="mt-3 text-sm text-red-600 dark:text-red-400">
            {healthQuery.isError
              ? 'The FastAPI backend is unavailable.'
              : connectionQuery.error instanceof ApiError
                ? connectionQuery.error.message
                : 'GitHub authentication could not be verified.'}
          </p>
        )}
      </section>

      <div className="grid gap-6 xl:grid-cols-2">
        <section className="surface-card p-5" aria-labelledby="register-heading">
          <h3 id="register-heading" className="text-sm font-bold text-app-text">Register repository</h3>
          <form className="mt-4 space-y-4" onSubmit={submitRegistration} noValidate>
            <div className="grid gap-4 sm:grid-cols-2">
              <Field label="Owner" error={formErrors.owner}>
                <input className="input-field" value={registration.owner} onChange={(event) => setRegistration({ ...registration, owner: event.target.value })} placeholder="octocat" />
              </Field>
              <Field label="Repository name" error={formErrors.name}>
                <input className="input-field" value={registration.name} onChange={(event) => setRegistration({ ...registration, name: event.target.value })} placeholder="hello-world" />
              </Field>
            </div>
            <Field label="Repository URL" error={formErrors.url}>
              <input className="input-field" value={registration.url} onChange={(event) => setRegistration({ ...registration, url: event.target.value })} placeholder="https://github.com/octocat/hello-world" />
            </Field>
            <div className="grid gap-4 sm:grid-cols-2">
              <Field label="Default branch" error={formErrors.default_branch}>
                <input className="input-field" value={registration.default_branch} onChange={(event) => setRegistration({ ...registration, default_branch: event.target.value })} />
              </Field>
              <Field label="Provider" error={formErrors.provider}>
                <select className="input-field" value={registration.provider} onChange={(event) => setRegistration({ ...registration, provider: event.target.value as RepositoryCreate['provider'] })}>
                  <option value="github_cloud">GitHub Cloud</option>
                  <option value="github_enterprise">GitHub Enterprise</option>
                </select>
              </Field>
            </div>
            <button type="submit" className="btn-primary" disabled={registerMutation.isPending}>
              {registerMutation.isPending ? <Loader2 className="h-4 w-4 animate-spin" /> : <Github className="h-4 w-4" />}
              {registerMutation.isPending ? 'Registering...' : 'Register repository'}
            </button>
          </form>
        </section>

        <section className="surface-card p-5" aria-labelledby="repositories-heading">
          <div className="flex items-center justify-between gap-3">
            <h3 id="repositories-heading" className="text-sm font-bold text-app-text">Registered repositories</h3>
            <button type="button" className="btn-secondary px-2.5" onClick={() => repositoriesQuery.refetch()} disabled={repositoriesQuery.isFetching}>
              <RefreshCw className={`h-4 w-4 ${repositoriesQuery.isFetching ? 'animate-spin' : ''}`} />
              Refresh
            </button>
          </div>
          <div className="mt-4">
            {repositoriesQuery.isLoading ? (
              <LoadingSkeleton rows={3} message="Loading repositories..." />
            ) : repositoriesQuery.isError ? (
              <ErrorState message={repositoriesQuery.error instanceof ApiError ? repositoriesQuery.error.message : 'Unable to load repositories.'} onRetry={() => repositoriesQuery.refetch()} />
            ) : repositories.length === 0 ? (
              <EmptyState title="No repositories registered" description="Register the first repository to begin pull request analysis." />
            ) : (
              <div className="max-h-80 space-y-2 overflow-y-auto pr-1">
                {repositories.map((repository) => (
                  <RepositoryRow
                    key={repository.id}
                    repository={repository}
                    selected={selectedRepository === repository.full_name}
                    onSelect={() => setSelectedRepository(repository.full_name)}
                    onDelete={() => setDeleteTarget(repository)}
                    deleteDisabled={deleteMutation.isPending}
                  />
                ))}
              </div>
            )}
          </div>
        </section>
      </div>

      <section className="surface-card p-5" aria-labelledby="analyze-heading">
        <h3 id="analyze-heading" className="text-sm font-bold text-app-text">Analyze pull request</h3>
        <form className="mt-4 grid gap-4 md:grid-cols-[minmax(240px,1fr)_220px_auto] md:items-end" onSubmit={submitAnalysis} noValidate>
          <Field label="Repository" error={formErrors.repository}>
            <select className="input-field" value={selectedRepository} onChange={(event) => setSelectedRepository(event.target.value)}>
              <option value="">Select a repository</option>
              {repositories.map((repository) => (
                <option key={repository.id} value={repository.full_name}>{repository.full_name}</option>
              ))}
            </select>
          </Field>
          <Field label="Pull request number" error={formErrors.pr_number}>
            <input className="input-field" inputMode="numeric" value={prNumber} onChange={(event) => setPrNumber(event.target.value)} placeholder="123" />
          </Field>
          <button
            type="submit"
            className="btn-primary md:mb-px"
            disabled={analyzeMutation.isPending || isAnalysisActive}
          >
            {analyzeMutation.isPending || isAnalysisActive
              ? <Loader2 className="h-4 w-4 animate-spin" />
              : <ShieldCheck className="h-4 w-4" />}
            {analyzeMutation.isPending
              ? 'Queueing analysis...'
              : isAnalysisActive
                ? 'Analysis in progress...'
                : 'Analyze Pull Request'}
          </button>
        </form>
        {analysisError && (
          <div className="mt-4 rounded-md border border-red-200 bg-red-50 p-3 text-sm text-red-700 dark:border-red-900/60 dark:bg-red-950/40 dark:text-red-300" role="alert">
            {analysisError}
          </div>
        )}
      </section>

      {activeJobId && (
        <section className="space-y-4" aria-label="Pull request analysis job">
          {jobStatusQuery.isError ? (
            <div className="space-y-3">
              <ErrorState
                title="Unable to load analysis status"
                message={
                  jobStatusQuery.error instanceof ApiError
                    ? jobStatusQuery.error.message
                    : 'The job status could not be retrieved. Retry or clear this job.'
                }
                onRetry={() => jobStatusQuery.refetch()}
              />
              <button
                type="button"
                className="btn-secondary text-xs"
                onClick={() => updateActiveJobId(null)}
              >
                Clear saved job
              </button>
            </div>
          ) : (
            <AnalysisJobProgress
              job={jobStatus}
              loading={jobStatusQuery.isLoading}
              onClear={() => updateActiveJobId(null)}
            />
          )}

          {jobStatus && importedPullRequestQuery.isError && (
            <ErrorState
              title="Pull request details unavailable"
              message={
                importedPullRequestQuery.error instanceof ApiError
                  ? importedPullRequestQuery.error.message
                  : 'The PR was imported, but its persisted details could not be loaded.'
              }
              onRetry={() => importedPullRequestQuery.refetch()}
            />
          )}
          {jobResultsQuery.isError && (
            <ErrorState
              title="Analysis results unavailable"
              message={
                jobResultsQuery.error instanceof ApiError
                  ? jobResultsQuery.error.message
                  : 'Persisted analysis results could not be loaded.'
              }
              onRetry={() => jobResultsQuery.refetch()}
            />
          )}

          {jobStatus && (
            <AnalysisResultPanel
              job={jobStatus}
              analysis={analysis}
              importedPullRequest={importedPullRequest}
              importedPullRequestLoading={importedPullRequestQuery.isLoading}
              fileFilter={fileFilter}
              onFileFilterChange={setFileFilter}
            />
          )}
        </section>
      )}

      <ConfirmModal
        isOpen={deleteTarget !== null}
        onClose={() => setDeleteTarget(null)}
        onConfirm={() => {
          if (deleteTarget) deleteMutation.mutate(deleteTarget);
        }}
        title={deleteTarget ? `Delete ${deleteTarget.full_name}?` : 'Delete repository'}
        message={
          deleteTarget
            ? `This removes ${deleteTarget.full_name} and its imported pull request data from TestImpact AI. The repository on GitHub will not be affected.`
            : ''
        }
        confirmLabel="Delete repository"
        isLoading={deleteMutation.isPending}
        variant="danger"
      />
    </div>
  );
};

const AnalysisJobProgress: React.FC<{
  job?: AnalysisJobStatusResponse;
  loading: boolean;
  onClear: () => void;
}> = ({ job, loading, onClear }) => {
  if (!job) {
    return (
      <section className="surface-card p-5" role="status" aria-live="polite">
        <div className="flex items-center gap-3">
          <Loader2 className="h-5 w-5 animate-spin text-indigo-600" />
          <div>
            <h3 className="text-sm font-bold text-app-text">
              {loading ? 'Restoring analysis status…' : 'Waiting for job status…'}
            </h3>
            <p className="mt-1 text-xs text-app-text-secondary">
              The worker runs this analysis independently of the request. This view refreshes automatically.
            </p>
          </div>
        </div>
      </section>
    );
  }

  const isActive = job.status === 'QUEUED' || job.status === 'RUNNING';
  const isFailed = job.status === 'FAILED';

  return (
    <section className="surface-card overflow-hidden" aria-labelledby="job-progress-heading">
      <div className="border-b border-app-border p-5">
        <div className="flex flex-col gap-4 sm:flex-row sm:items-start sm:justify-between">
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <h3 id="job-progress-heading" className="text-base font-bold text-app-text">
                Analysis job
              </h3>
              <JobStatusPill status={job.status} />
            </div>
            <p className="mt-1 text-sm text-app-text-secondary">
              {job.repository} <span className="font-mono">#{job.pr_number}</span>
              <span className="mx-2 text-app-border-strong">·</span>
              Attempt {job.attempt_count || 0}
            </p>
            <code className="mt-2 block break-all text-[11px] text-app-text-secondary">
              Job ID: {job.job_id}
            </code>
          </div>
          <div className="flex shrink-0 items-center gap-2">
            {isActive && (
              <span className="inline-flex items-center gap-2 rounded-full bg-indigo-50 px-3 py-1.5 text-xs font-medium text-indigo-700 dark:bg-indigo-950/40 dark:text-indigo-300">
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
                Live updates
              </span>
            )}
            <button type="button" className="btn-secondary px-3 py-1.5 text-xs" onClick={onClear}>
              Dismiss
            </button>
          </div>
        </div>

        <div className="mt-5">
          <div className="flex items-center justify-between gap-3 text-xs">
            <span className="font-semibold text-app-text">
              {job.current_stage
                ? `Current stage: ${stageLabel(job.current_stage)}`
                : job.status === 'QUEUED'
                  ? 'Waiting for a worker'
                  : 'No stage has started'}
            </span>
            <span className="font-mono font-semibold text-indigo-600 dark:text-indigo-300">
              {job.progress}%
            </span>
          </div>
          <div
            className="mt-2 h-2.5 overflow-hidden rounded-full bg-app-muted"
            role="progressbar"
            aria-label="Overall analysis progress"
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={job.progress}
          >
            <div
              className={`h-full rounded-full transition-all duration-700 ${
                isFailed ? 'bg-red-500' : 'bg-indigo-600'
              }`}
              style={{ width: `${Math.min(100, Math.max(0, job.progress))}%` }}
            />
          </div>
          <p className="mt-2 text-xs text-app-text-secondary" aria-live="polite">
            {job.status === 'QUEUED'
              ? 'Queued in the database. The background worker will start automatically.'
              : job.status === 'RUNNING'
                ? 'Processing continues in the background; stage status refreshes automatically.'
                : job.status === 'FAILED'
                  ? 'The worker recorded a failure. Review the error details below.'
                  : job.status === 'PARTIALLY_COMPLETED'
                    ? 'Analysis finished with warnings or unresolved relationships.'
                    : job.status === 'EMPTY_DIFF'
                      ? 'The pull request was imported, but it contains no changed files.'
                      : 'All analysis stages completed.'}
          </p>
        </div>
      </div>

      <ol className="grid gap-0 divide-y divide-app-border sm:grid-cols-2 sm:divide-y-0 lg:grid-cols-3">
        {ANALYSIS_STAGES.map((definition) => {
          const stage = job.stages.find((item) => item.stage_key === definition.key);
          const stageStatus = stage?.status ?? 'WAITING';
          const isCurrent = job.current_stage === definition.key && isActive;
          return (
            <li
              key={definition.key}
              className={`flex min-w-0 gap-3 p-4 ${
                isCurrent ? 'bg-indigo-50/60 dark:bg-indigo-950/20' : ''
              }`}
            >
              <StageStatusIcon status={stageStatus} active={isCurrent} />
              <div className="min-w-0 flex-1">
                <div className="flex items-start justify-between gap-2">
                  <p className="text-xs font-bold text-app-text">{definition.label}</p>
                  <span className="shrink-0 text-[10px] font-semibold uppercase tracking-wide text-app-text-secondary">
                    {stageStatus.replace(/_/g, ' ')}
                  </span>
                </div>
                <p className="mt-1 text-[11px] leading-relaxed text-app-text-secondary">
                  {definition.detail}
                </p>
                {stage && (
                  <div className="mt-2">
                    <div className="flex justify-between text-[10px] text-app-text-secondary">
                      <span>
                        {stage.finished_at
                          ? `Finished ${formatDateTime(stage.finished_at)}`
                          : stage.started_at
                            ? `Started ${formatDateTime(stage.started_at)}`
                            : 'Waiting to start'}
                      </span>
                      <span>{stage.progress}%</span>
                    </div>
                    <div className="mt-1 h-1 overflow-hidden rounded bg-app-muted">
                      <div
                        className={`h-full transition-all duration-500 ${
                          stageStatus === 'FAILED' ? 'bg-red-500' : 'bg-indigo-500'
                        }`}
                        style={{ width: `${Math.min(100, Math.max(0, stage.progress))}%` }}
                      />
                    </div>
                  </div>
                )}
              </div>
            </li>
          );
        })}
      </ol>

      {(job.errors.length > 0 || job.warnings.length > 0) && (
        <div className="grid gap-3 border-t border-app-border p-4 md:grid-cols-2">
          {job.errors.length > 0 && (
            <MessageList title="Errors" messages={job.errors} tone="error" />
          )}
          {job.warnings.length > 0 && (
            <MessageList title="Warnings" messages={job.warnings} tone="warning" />
          )}
        </div>
      )}
    </section>
  );
};

const AnalysisResultPanel: React.FC<{
  job: AnalysisJobStatusResponse;
  analysis: GitHubPRAnalysisResult | null;
  importedPullRequest: ImportedPullRequest | null;
  importedPullRequestLoading: boolean;
  fileFilter: string;
  onFileFilterChange: (value: string) => void;
}> = ({
  job,
  analysis,
  importedPullRequest,
  importedPullRequestLoading,
  fileFilter,
  onFileFilterChange,
}) => {
  const filteredFiles = useMemo(() => {
    const processed = analysis?.processed_files ?? [];
    const query = fileFilter.trim().toLowerCase();
    return query
      ? processed.filter((file) => file.file_path.toLowerCase().includes(query))
      : processed;
  }, [analysis?.processed_files, fileFilter]);
  const summary = importedPullRequest?.changed_files.reduce(
    (result, file) => ({
      additions: result.additions + file.lines_added,
      deletions: result.deletions + file.lines_deleted,
    }),
    { additions: 0, deletions: 0 }
  );
  const astByPath = new Map(
    (analysis?.ast_analysis.files ?? []).map((file) => [file.file_path, file])
  );
  const dependency = analysis?.dependency_analysis;

  return (
    <section className="surface-card p-5" aria-labelledby="result-heading">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h3 id="result-heading" className="text-sm font-bold text-app-text">
            Pull request analysis
          </h3>
          <p className="mt-1 text-xs text-app-text-secondary">
            Results appear here as each stage commits them to the database.
          </p>
        </div>
        {job.analysis_job_id && (
          <code className="max-w-full break-all text-[11px] text-app-text-secondary">
            Analysis ID: {job.analysis_job_id}
          </code>
        )}
      </div>

      {!importedPullRequest && importedPullRequestLoading && (
        <div className="mt-4">
          <LoadingSkeleton rows={2} message="Loading persisted pull request details..." />
        </div>
      )}

      {importedPullRequest && (
        <>
          <div className="mt-5 grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
            <ResultItem label="Title" value={importedPullRequest.title} />
            <ResultItem label="PR state" value={importedPullRequest.status} />
            <ResultItem label="Author" value={importedPullRequest.author ?? 'Not provided'} />
            <ResultItem label="Created" value={formatDateTime(importedPullRequest.created_at)} />
            <ResultItem label="Base branch" value={importedPullRequest.base_branch} mono />
            <ResultItem label="Head branch" value={importedPullRequest.head_branch} mono />
          </div>
          {importedPullRequest.description && (
            <div className="mt-4">
              <p className="field-label">Description</p>
              <p className="whitespace-pre-wrap rounded-md border border-app-border bg-app-muted/40 p-3 text-sm text-app-text-secondary">
                {importedPullRequest.description}
              </p>
            </div>
          )}
        </>
      )}

      {analysis ? (
        <>
          <div className="mt-5 grid grid-cols-2 gap-3 sm:grid-cols-3 xl:grid-cols-8">
            <SummaryItem label="Changed files" value={analysis.changed_files.length} />
            <SummaryItem label="Commits" value={analysis.commits.length} />
            <SummaryItem label="AST eligible" value={analysis.processed_files.filter((file) => file.is_ast_eligible).length} />
            <SummaryItem label="AST symbols changed" value={analysis.ast_analysis.files.reduce((count, file) => count + file.symbols.length, 0)} />
            <SummaryItem label="Graph nodes" value={dependency?.dependency_nodes.length ?? 0} />
            <SummaryItem label="Graph edges" value={dependency?.dependency_edges.length ?? 0} />
            {summary && (
              <>
                <SummaryItem label="Lines added" value={summary.additions} />
                <SummaryItem label="Lines removed" value={summary.deletions} />
              </>
            )}
          </div>

          <div className="mt-5 grid gap-4 lg:grid-cols-2">
            <div className="rounded-lg border border-app-border p-4">
              <h4 className="text-xs font-bold uppercase tracking-wide text-app-text-secondary">
                File classification
              </h4>
              <div className="mt-3 flex flex-wrap gap-2">
                {Object.entries(analysis.classification_summary).length ? (
                  Object.entries(analysis.classification_summary).map(([name, count]) => (
                    <span key={name} className="rounded-full border border-app-border bg-app-muted/40 px-3 py-1.5 text-xs text-app-text">
                      {name.replace(/_/g, ' ')} <strong className="ml-1">{count}</strong>
                    </span>
                  ))
                ) : (
                  <p className="text-xs text-app-text-secondary">No changed files were returned.</p>
                )}
              </div>
            </div>
            <div className="rounded-lg border border-app-border p-4">
              <h4 className="text-xs font-bold uppercase tracking-wide text-app-text-secondary">
                Commit range
              </h4>
              <div className="mt-3 grid gap-2 text-xs">
                <p className="break-all text-app-text">
                  <span className="mr-2 text-app-text-secondary">Base</span>
                  <code>{analysis.base_commit ?? 'Unavailable'}</code>
                </p>
                <p className="break-all text-app-text">
                  <span className="mr-2 text-app-text-secondary">Head</span>
                  <code>{analysis.head_commit ?? 'Unavailable'}</code>
                </p>
              </div>
            </div>
          </div>

          <div className="mt-6">
            <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
              <div>
                <h4 className="text-sm font-bold text-app-text">Changed files and parsing status</h4>
                <p className="mt-1 text-xs text-app-text-secondary">
                  Classification and AST outcomes are taken from the persisted worker results.
                </p>
              </div>
              <label className="relative block sm:w-72">
                <span className="sr-only">Filter changed files</span>
                <Search className="pointer-events-none absolute left-3 top-2.5 h-4 w-4 text-app-text-secondary" />
                <input
                  className="input-field pl-9"
                  value={fileFilter}
                  onChange={(event) => onFileFilterChange(event.target.value)}
                  placeholder="Filter file paths"
                />
              </label>
            </div>
            {filteredFiles.length ? (
              <div className="mt-3 divide-y divide-app-border rounded-lg border border-app-border">
                {filteredFiles.map((file) => {
                  const ast = astByPath.get(file.file_path);
                  return (
                    <div key={file.file_path} className="flex flex-col gap-2 p-3 sm:flex-row sm:items-center sm:justify-between">
                      <div className="min-w-0">
                        <code className="block break-all text-xs font-medium text-app-text">{file.file_path}</code>
                        <div className="mt-1 flex flex-wrap gap-1.5 text-[10px]">
                          <span className="rounded bg-app-muted px-2 py-0.5 text-app-text-secondary">{file.classification.replace(/_/g, ' ')}</span>
                          <span className="rounded bg-app-muted px-2 py-0.5 text-app-text-secondary">{file.change_type}</span>
                          {file.language && <span className="rounded bg-app-muted px-2 py-0.5 text-app-text-secondary">{file.language}</span>}
                          {file.is_excluded && <span className="rounded bg-amber-50 px-2 py-0.5 text-amber-800 dark:bg-amber-950/40 dark:text-amber-200">excluded from AST</span>}
                        </div>
                        {file.exclusion_reason && <p className="mt-1 text-[11px] text-app-text-secondary">{file.exclusion_reason}</p>}
                      </div>
                      <div className="flex shrink-0 flex-wrap items-center gap-2 text-xs">
                        <span className="text-emerald-700 dark:text-emerald-300">+{file.additions}</span>
                        <span className="text-red-700 dark:text-red-300">-{file.deletions}</span>
                        {ast && <ParseStatusPill status={ast.parse_status} />}
                      </div>
                    </div>
                  );
                })}
              </div>
            ) : (
              <p className="mt-3 rounded-lg border border-dashed border-app-border-strong p-5 text-center text-sm text-app-text-secondary">
                {analysis.processed_files.length
                  ? 'No changed files match the filter.'
                  : 'No changed files were found in this pull request.'}
              </p>
            )}
          </div>

          <div className="mt-6">
            <h4 className="text-sm font-bold text-app-text">AST symbol and import changes</h4>
            {analysis.ast_analysis.files.length ? (
              <div className="mt-3 space-y-3">
                {analysis.ast_analysis.files.map((file) => (
                  <article key={file.file_path} className="rounded-lg border border-app-border p-4">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <code className="break-all text-xs font-semibold text-app-text">{file.file_path}</code>
                      <ParseStatusPill status={file.parse_status} />
                    </div>
                    {file.error && <p className="mt-2 text-xs text-amber-700 dark:text-amber-300">{file.error}</p>}
                    {file.symbols.length ? (
                      <ul className="mt-3 space-y-2">
                        {file.symbols.map((symbol) => (
                          <li key={`${symbol.stable_id}-${symbol.change_type}`} className="flex flex-wrap items-center gap-2 text-xs">
                            <span className={`rounded px-2 py-0.5 font-semibold ${
                              symbol.change_type === 'added'
                                ? 'bg-emerald-50 text-emerald-700 dark:bg-emerald-950/40 dark:text-emerald-300'
                                : symbol.change_type === 'deleted'
                                  ? 'bg-red-50 text-red-700 dark:bg-red-950/40 dark:text-red-300'
                                  : 'bg-amber-50 text-amber-800 dark:bg-amber-950/40 dark:text-amber-200'
                            }`}>{symbol.change_type}</span>
                            <span className="font-medium text-app-text">{symbol.type} {symbol.name}</span>
                            <span className="font-mono text-app-text-secondary">L{symbol.start_line}–{symbol.end_line}</span>
                          </li>
                        ))}
                      </ul>
                    ) : (
                      <p className="mt-3 text-xs text-app-text-secondary">No symbol changes detected in this file.</p>
                    )}
                    {file.imports.length > 0 && (
                      <details className="mt-3">
                        <summary className="cursor-pointer text-xs font-medium text-app-text-secondary">
                          {file.imports.length} import change{file.imports.length === 1 ? '' : 's'}
                        </summary>
                        <ul className="mt-2 space-y-1">
                          {file.imports.map((item, index) => (
                            <li key={`${item.module}-${item.start_line}-${index}`} className="text-xs text-app-text-secondary">
                              <code>{item.module}</code> · {item.change_type} · line {item.start_line}
                            </li>
                          ))}
                        </ul>
                      </details>
                    )}
                  </article>
                ))}
              </div>
            ) : (
              <p className="mt-3 text-sm text-app-text-secondary">AST results have not been persisted yet.</p>
            )}
          </div>

          {dependency && (
            <div className="mt-6 space-y-4">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div>
                  <h4 className="text-sm font-bold text-app-text">Dependency analysis</h4>
                  <p className="mt-1 text-xs text-app-text-secondary">
                    Static call relationships resolved from changed and indexed repository sources.
                  </p>
                </div>
                <JobStatusPill status={dependency.status} />
              </div>
              <DependencyGraph analysis={dependency} />
              {dependency.unresolved_relationships.length > 0 && (
                <div className="rounded-lg border border-amber-300 bg-amber-50/60 p-4 dark:border-amber-900/60 dark:bg-amber-950/20">
                  <h5 className="text-xs font-bold text-amber-900 dark:text-amber-200">
                    Unresolved call relationships ({dependency.unresolved_relationships.length})
                  </h5>
                  <ul className="mt-2 space-y-2">
                    {dependency.unresolved_relationships.slice(0, 20).map((item, index) => (
                      <li key={`${item.file_path}-${item.start_line}-${index}`} className="text-xs text-amber-900 dark:text-amber-100">
                        <code>{item.file_path}:{item.start_line}</code>
                        <span className="mx-1">→</span>
                        <code>{item.target}</code>
                        <span className="ml-2 font-semibold">{item.confidence ?? 'UNRESOLVED'}</span>
                        <span className="ml-2 text-amber-800/80 dark:text-amber-200/80">({item.reason})</span>
                        {(item.candidate_ids ?? []).length > 0 && (
                          <span className="mt-1 block break-all text-amber-800/80 dark:text-amber-200/80">
                            Candidates: {(item.candidate_ids ?? []).map((id) => {
                              const node = dependency.dependency_nodes.find((candidate) => candidate.id === id);
                              return node ? `${node.name} (${node.file_path})` : id;
                            }).join(', ')}
                          </span>
                        )}
                        {(item.resolution_attempts ?? []).length > 0 && (
                          <span className="mt-1 block text-amber-800/80 dark:text-amber-200/80">
                            Tried: {(item.resolution_attempts ?? []).join(' → ')}
                          </span>
                        )}
                      </li>
                    ))}
                  </ul>
                  {dependency.unresolved_relationships.length > 20 && (
                    <p className="mt-2 text-[11px] text-amber-800 dark:text-amber-200">
                      Showing the first 20 unresolved relationships.
                    </p>
                  )}
                </div>
              )}
              {dependency.limitations.length > 0 && (
                <MessageList title="Analysis limitations" messages={dependency.limitations} tone="info" />
              )}
            </div>
          )}

          {analysis.warnings.length > 0 && (
            <div className="mt-6">
              <MessageList title="Analysis warnings" messages={analysis.warnings} tone="warning" />
            </div>
          )}
          {analysis.errors.length > 0 && (
            <div className="mt-3">
              <MessageList title="Analysis errors" messages={analysis.errors} tone="error" />
            </div>
          )}
        </>
      ) : (
        <div className="mt-5 rounded-lg border border-dashed border-app-border-strong p-5 text-center">
          {job.status === 'FAILED' ? (
            <p className="text-sm text-app-text-secondary">
              No complete analysis result is available. See the persisted job errors above.
            </p>
          ) : (
            <div className="inline-flex items-center gap-2 text-sm text-app-text-secondary" role="status">
              <Loader2 className="h-4 w-4 animate-spin text-indigo-600" />
              Waiting for persisted stage results…
            </div>
          )}
        </div>
      )}

      {importedPullRequest && importedPullRequest.diff && (
        <details className="mt-6">
          <summary className="cursor-pointer text-sm font-bold text-app-text">Pull request diff</summary>
          <pre className="mt-3 max-h-96 overflow-auto rounded-md border border-app-border bg-slate-950 p-4 text-xs leading-relaxed text-slate-200">
            {importedPullRequest.diff}
          </pre>
        </details>
      )}
    </section>
  );
};

const StageStatusIcon: React.FC<{ status: string; active: boolean }> = ({ status, active }) => {
  if (status === 'COMPLETED') {
    return <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-emerald-600 dark:text-emerald-400" />;
  }
  if (status === 'FAILED') {
    return <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-red-600 dark:text-red-400" />;
  }
  if (active || status === 'RUNNING') {
    return <Loader2 className="mt-0.5 h-4 w-4 shrink-0 animate-spin text-indigo-600 dark:text-indigo-300" />;
  }
  return <Circle className="mt-0.5 h-4 w-4 shrink-0 text-app-text-secondary/50" />;
};

const JobStatusPill: React.FC<{ status: string }> = ({ status }) => {
  const tone = status === 'COMPLETED'
    ? 'bg-emerald-50 text-emerald-700 dark:bg-emerald-950/40 dark:text-emerald-300'
    : status === 'FAILED'
      ? 'bg-red-50 text-red-700 dark:bg-red-950/40 dark:text-red-300'
      : status === 'PARTIALLY_COMPLETED'
        ? 'bg-amber-50 text-amber-800 dark:bg-amber-950/40 dark:text-amber-200'
        : status === 'RUNNING'
          ? 'bg-indigo-50 text-indigo-700 dark:bg-indigo-950/40 dark:text-indigo-300'
          : 'bg-app-muted text-app-text-secondary';
  return (
    <span className={`inline-flex rounded-full px-2.5 py-1 text-[10px] font-bold uppercase tracking-wide ${tone}`}>
      {status.replace(/_/g, ' ')}
    </span>
  );
};

const ParseStatusPill: React.FC<{ status: string }> = ({ status }) => {
  const tone = status === 'success'
    ? 'bg-emerald-50 text-emerald-700 dark:bg-emerald-950/40 dark:text-emerald-300'
    : status === 'skipped'
      ? 'bg-app-muted text-app-text-secondary'
      : 'bg-amber-50 text-amber-800 dark:bg-amber-950/40 dark:text-amber-200';
  return (
    <span className={`rounded-full px-2.5 py-1 text-[10px] font-semibold ${tone}`}>
      AST: {status.replace(/_/g, ' ')}
    </span>
  );
};

const MessageList: React.FC<{
  title: string;
  messages: string[];
  tone: 'error' | 'warning' | 'info';
}> = ({ title, messages, tone }) => {
  const styles = tone === 'error'
    ? 'border-red-200 bg-red-50/70 text-red-800 dark:border-red-900/60 dark:bg-red-950/20 dark:text-red-200'
    : tone === 'warning'
      ? 'border-amber-200 bg-amber-50/70 text-amber-900 dark:border-amber-900/60 dark:bg-amber-950/20 dark:text-amber-100'
      : 'border-app-border bg-app-muted/40 text-app-text-secondary';
  return (
    <div className={`rounded-lg border p-4 ${styles}`}>
      <h5 className="text-xs font-bold">{title}</h5>
      <ul className="mt-2 list-inside list-disc space-y-1 text-xs">
        {messages.map((message, index) => <li key={`${index}-${message}`}>{message}</li>)}
      </ul>
    </div>
  );
};

const StatusIndicator: React.FC<{ label: string; status: 'Checking' | 'Connected' | 'Unavailable' }> = ({ label, status }) => (
  <div className={`inline-flex items-center gap-2 rounded-full border px-3 py-1 text-xs font-medium ${
    status === 'Connected'
      ? 'border-emerald-200 bg-emerald-50 text-emerald-700 dark:border-emerald-900/60 dark:bg-emerald-950/40 dark:text-emerald-300'
      : status === 'Unavailable'
        ? 'border-red-200 bg-red-50 text-red-700 dark:border-red-900/60 dark:bg-red-950/40 dark:text-red-300'
        : 'border-app-border bg-app-muted text-app-text-secondary'
  }`}>
    <span className={`h-2 w-2 rounded-full ${status === 'Connected' ? 'bg-emerald-500' : status === 'Unavailable' ? 'bg-red-500' : 'animate-pulse bg-slate-400'}`} />
    {label}: {status}
  </div>
);

const Field: React.FC<{ label: string; error?: string; children: React.ReactNode }> = ({ label, error, children }) => (
  <label className="block">
    <span className="field-label">{label}</span>
    {children}
    {error && <span className="mt-1 block text-xs font-medium text-red-600 dark:text-red-400">{error}</span>}
  </label>
);

const RepositoryRow: React.FC<{
  repository: Repository;
  selected: boolean;
  onSelect: () => void;
  onDelete: () => void;
  deleteDisabled: boolean;
}> = ({ repository, selected, onSelect, onDelete, deleteDisabled }) => (
  <div className={`rounded-md border p-3 ${selected ? 'border-indigo-500 bg-indigo-50/60 dark:bg-indigo-950/20' : 'border-app-border bg-app-surface'}`}>
    <div className="flex items-start justify-between gap-3">
      <button type="button" className="min-w-0 text-left" onClick={onSelect}>
        <span className="block truncate text-sm font-semibold text-app-text">{repository.full_name}</span>
        <span className="mt-1 block text-xs text-app-text-secondary">ID {repository.id} · {repository.provider} · {repository.default_branch}</span>
        <span className="mt-1 block text-xs text-app-text-secondary">{formatDateTime(repository.created_at)}</span>
      </button>
      <div className="flex shrink-0 items-center gap-1">
        {repository.url && (
          <a href={repository.url} target="_blank" rel="noopener noreferrer" aria-label={`Open ${repository.full_name} on GitHub`} className="rounded p-1.5 text-app-text-secondary hover:bg-app-muted hover:text-app-text">
            <ExternalLink className="h-4 w-4" />
          </a>
        )}
        <button
          type="button"
          onClick={onDelete}
          disabled={deleteDisabled}
          aria-label={`Delete ${repository.full_name}`}
          title="Delete repository"
          className="rounded p-1.5 text-app-text-secondary hover:bg-red-50 hover:text-red-600 disabled:cursor-not-allowed disabled:opacity-50 dark:hover:bg-red-950/40 dark:hover:text-red-400"
        >
          <Trash2 className="h-4 w-4" />
        </button>
      </div>
    </div>
  </div>
);

const ResultItem: React.FC<{ label: string; value: string; mono?: boolean }> = ({ label, value, mono }) => (
  <div className="rounded-md border border-app-border bg-app-muted/40 p-3">
    <p className="text-xs font-semibold uppercase tracking-wide text-app-text-secondary">{label}</p>
    <p className={`mt-1 break-words text-sm text-app-text ${mono ? 'font-mono text-xs' : ''}`}>{value}</p>
  </div>
);

const SummaryItem: React.FC<{ label: string; value: number; positive?: boolean }> = ({ label, value, positive }) => (
  <div className="rounded-md border border-app-border p-3 text-center">
    <p className="text-xs text-app-text-secondary">{label}</p>
    <p className={`mt-1 text-lg font-bold ${positive ? 'text-emerald-600 dark:text-emerald-400' : 'text-app-text'}`}>{value}</p>
  </div>
);
