# GitHub PR Analysis: Asynchronous Architecture

## Summary

`POST /analyze-pr` now validates the request, persists a `QUEUED` task, and returns `202 Accepted`. The database stores queue state, progress, per-stage results, warnings, errors, metrics, and execution timestamps. A background worker started by the FastAPI lifespan executes the existing pipeline; the HTTP request does not call GitHub or perform AST/dependency analysis.

The database is the durable source of truth for job state and outputs. GitHub requests, parsing, indexing, and graph construction remain application work and run outside database transactions.

## Current request flow

```text
Client
  -> POST /analyze-pr
     -> validate request and locate registered repository
     -> insert GitHubAnalysisTask(status=QUEUED)
     -> commit
     -> return 202 { job_id, status, status_url, results_url }

FastAPI lifespan
  -> starts the database-polling GitHubAnalysisWorker thread

Worker
  -> atomically claim a queued/expired task and set a lease
  -> PR import and persistence
  -> file classification
  -> changed-file AST analysis
  -> repository symbol indexing
  -> dependency analysis
  -> finalization
  -> persist each stage and complete the task
```

The execution order and existing analysis functions are retained. The change is the execution boundary and persistence model, not the classification, AST, symbol-resolution, or graph algorithms.

## Worker and database behavior

- The worker polls durable task rows, so queued work survives an API-process restart.
- Task claims use a conditional database update. A lease is renewed during long runs; a task whose worker dies can be reclaimed after the lease expires.
- Each stage update uses a separate short-lived database session and commits its status, progress, result, warnings, errors, and metrics.
- The pipeline commits the request's initial DB transaction before making GitHub calls. It commits imported PR records before classification/AST work and commits analysis-job status changes before each later stage.
- No database transaction is intentionally held open during GitHub requests, source fetching, Tree-sitter parsing, repository indexing, or dependency resolution.
- The existing SQLite database creates the two new tables through the project's `Base.metadata.create_all()` startup behavior. No existing table columns are changed, and no Alembic migration is required by this implementation.
- SQLite remains appropriate for local development, but its single-writer behavior still limits throughput under concurrent API/worker writes. The claim/lease design avoids duplicate claims; it does not make SQLite a high-concurrency production queue.

## API contract

### Enqueue

`POST /analyze-pr`

Request:

```json
{
  "repository": "owner/repository",
  "pr_number": 42
}
```

Response: HTTP `202 Accepted`

```json
{
  "job_id": "uuid",
  "status": "QUEUED",
  "repository_id": 1,
  "repository": "owner/repository",
  "pr_number": 42,
  "status_url": "/analysis-jobs/uuid",
  "results_url": "/analysis-jobs/uuid/results"
}
```

The response no longer contains synchronous analysis results. A GitHub/upstream failure occurs after enqueue and is represented in the job state rather than as an error response to the original POST.

### Poll status and progress

`GET /analysis-jobs/{job_id}` returns:

- Job state (`QUEUED`, `RUNNING`, `COMPLETED`, `PARTIALLY_COMPLETED`, `FAILED`, or `EMPTY_DIFF`)
- Current stage and overall progress percentage
- Stage states, stage progress, result-availability indicators, timestamps, warnings, errors, and metrics
- Worker attempt count and start/finish timestamps

Stages, in order: `pr_import`, `file_classification`, `ast_analysis`, `repository_indexing`, `dependency_analysis`, and `finalization`.

### Retrieve results

`GET /analysis-jobs/{job_id}/results` returns stage result payloads as they become available and a composed `analysis` response once import, classification, and AST output exist. The response includes dependency graph data, unresolved relationships, warnings, and errors. The existing imported PR endpoint remains available at `GET /repositories/{repository_id}/pull-requests/{pr_number}` for persisted PR metadata, diff, changed files, and commits.

## Failure and partial completion

- An exception during PR import marks the import stage and task `FAILED`; the message is persisted for status/result retrieval.
- Existing AST/index behavior continues to represent per-file parsing/source problems as errors or warnings and can complete with `PARTIALLY_COMPLETED`.
- A worker crash leaves a leased `RUNNING` task; it becomes eligible for another claim when the lease expires. Reprocessing starts the pipeline again and refreshes stage results.
- No API timeout is increased. The initial request is short; a timeout or permission error from GitHub is recorded by the worker rather than holding the caller open.

## Files changed

### Models and schemas

- `app/models/github.py`: durable analysis task and stage tables, relationships, lease/progress/result fields.
- `app/models/__init__.py`, `app/main.py`: register new models in SQLAlchemy metadata.
- `app/schemas/github.py`: accepted, status, stage, and results API response schemas.

### Pipeline, worker, and routes

- `app/routers/github.py`: asynchronous enqueue endpoint and status/results endpoints; existing repository and imported-PR routes remain.
- `app/services/github_analysis_worker.py`: database polling, atomic task claims, leases/heartbeat, stage persistence, and task completion/failure handling.
- `app/services/pipeline_orchestrator.py`: retained the full analysis order; added stage callbacks and commit boundaries.
- `app/services/ast_analysis.py`, `app/services/dependency_analysis.py`: progress callbacks for changed-file AST processing and repository indexing.

### Tests and documentation

- `tests/test_ast_analysis.py`: verifies async acceptance, worker execution, stage/result retrieval, partial graph output, and persisted upstream failure.
- `tests/test_file_classifier.py`: verifies classification results through the asynchronous job path.
- `README.md`: documents worker startup and job APIs.
- `analyze-pr-api-workload.md`: retained as the historical pre-refactor baseline.

## Frontend compatibility

The frontend was intentionally left unchanged. Its current Analyze PR flow expects the old synchronous response, so it must later poll the returned `status_url` and retrieve `results_url` before presenting completed analysis. Backend Swagger documents the new contract immediately; until the frontend is updated, the UI should not be expected to render the full analysis result from the POST response.

## Operational notes

- The worker starts automatically when the FastAPI lifespan starts; `run_server.bat` already starts that application.
- In a multi-process ASGI deployment, each application process can start a polling worker. Conditional claims and task leases prevent simultaneous ownership of the same task, but SQLite can still experience write contention.
- The current implementation is a database-polled background thread within each ASGI process, not a separately deployed broker/worker service. It removes analysis from the request lifecycle and persists recoverable state, while keeping infrastructure and dependencies unchanged.
