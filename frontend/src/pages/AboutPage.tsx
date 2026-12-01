import React from 'react';
import {
  CheckCircle2,
  Database,
  FileCode2,
  GitBranch,
  Github,
  GitPullRequest,
  Network,
  Server,
} from 'lucide-react';

const PIPELINE_STAGES = [
  {
    title: 'PR import',
    detail: 'Fetches PR metadata, commits, changed files, and diff, then persists the import.',
    icon: GitPullRequest,
  },
  {
    title: 'File classification',
    detail: 'Categorizes changed files and identifies files eligible for source parsing.',
    icon: FileCode2,
  },
  {
    title: 'AST comparison',
    detail: 'Compares symbols and imports between the PR base and head commits.',
    icon: GitBranch,
  },
  {
    title: 'Repository indexing',
    detail: 'Reuses parsed head sources and indexes a bounded set of unchanged source files.',
    icon: Database,
  },
  {
    title: 'Dependency analysis',
    detail: 'Resolves static call relationships and persists graph data, warnings, and limitations.',
    icon: Network,
  },
];

export const AboutPage: React.FC = () => (
  <div className="space-y-6">
    <section className="surface-card overflow-hidden border-t-4 border-t-indigo-600 p-6 sm:p-8">
      <div className="flex items-center gap-3">
        <span className="rounded-lg bg-indigo-50 p-3 text-indigo-600 dark:bg-indigo-950/50 dark:text-indigo-300">
          <Github className="h-6 w-6" />
        </span>
        <div>
          <p className="text-xs font-semibold uppercase tracking-wide text-app-text-secondary">
            TestImpact AI · GitHub workflow
          </p>
          <h2 className="mt-1 font-heading text-2xl font-extrabold text-app-text">
            Pull request impact analysis
          </h2>
        </div>
      </div>
      <p className="mt-5 max-w-4xl text-sm leading-relaxed text-app-text-secondary sm:text-base">
        TestImpact AI analyzes registered GitHub repositories and pull requests. The API
        queues each job quickly; a background worker performs the import and static
        analysis while the interface follows persisted progress and results.
      </p>
    </section>

    <section className="surface-card p-6">
      <div className="flex items-center gap-3">
        <Server className="h-5 w-5 text-indigo-600 dark:text-indigo-300" />
        <div>
          <h3 className="font-heading text-base font-bold text-app-text">End-to-end pipeline</h3>
          <p className="mt-1 text-xs text-app-text-secondary">
            These stages execute automatically and in order after the analysis job is queued.
          </p>
        </div>
      </div>
      <ol className="mt-5 grid gap-3 md:grid-cols-2 xl:grid-cols-3">
        {PIPELINE_STAGES.map((stage, index) => {
          const Icon = stage.icon;
          return (
            <li key={stage.title} className="rounded-lg border border-app-border bg-app-muted/30 p-4">
              <div className="flex items-center gap-2">
                <span className="flex h-7 w-7 items-center justify-center rounded-md bg-indigo-50 text-indigo-600 dark:bg-indigo-950/50 dark:text-indigo-300">
                  <Icon className="h-4 w-4" />
                </span>
                <span className="font-mono text-[11px] font-bold text-app-text-secondary">
                  0{index + 1}
                </span>
                <h4 className="text-sm font-bold text-app-text">{stage.title}</h4>
              </div>
              <p className="mt-3 text-xs leading-relaxed text-app-text-secondary">{stage.detail}</p>
            </li>
          );
        })}
      </ol>
    </section>

    <div className="grid gap-6 lg:grid-cols-2">
      <section className="surface-card p-6">
        <h3 className="font-heading text-base font-bold text-app-text">Observable job state</h3>
        <p className="mt-2 text-sm leading-relaxed text-app-text-secondary">
          Job and stage states, progress, timestamps, warnings, errors, metrics, and
          intermediate results are stored in the database. The frontend polls the job
          status and displays results as stages complete.
        </p>
        <div className="mt-4 flex items-start gap-2 rounded-md border border-emerald-200 bg-emerald-50/60 p-3 text-xs text-emerald-800 dark:border-emerald-900/50 dark:bg-emerald-950/20 dark:text-emerald-200">
          <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0" />
          <span>
            <code>POST /analyze-pr</code> returns a queued job.{' '}
            <code>GET /analysis-jobs/{'{job_id}'}</code> reports progress;{' '}
            <code>GET /analysis-jobs/{'{job_id}'}/results</code> returns persisted outputs.
          </span>
        </div>
      </section>

      <section className="surface-card p-6">
        <h3 className="font-heading text-base font-bold text-app-text">Current scope</h3>
        <ul className="mt-3 space-y-2.5 text-sm text-app-text-secondary">
          <li>Static analysis resolves relationships from available source structure; unresolved calls remain explicit.</li>
          <li>Repository indexing is bounded, so graph output can be partial and includes warnings.</li>
          <li>The analysis does not execute tests or guarantee runtime impact.</li>
          <li>Test execution and test recommendations are not part of the current static-analysis results.</li>
        </ul>
      </section>
    </div>
  </div>
);
