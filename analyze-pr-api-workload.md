# Analyze PR API Workload and Timeout Analysis (Pre-Refactor Baseline)

> **Historical baseline:** The synchronous request flow described below was the state before the asynchronous refactor. The implemented architecture and current API contract are documented in [analyze-pr-async-architecture.md](analyze-pr-async-architecture.md).

**Review date:** 1 December 2026  
**Scope:** Historical trace of the pre-refactor GitHub PR analysis path.

## Executive summary

`POST /analyze-pr` currently performs the full PR import and analysis synchronously before returning its response. One request does GitHub API calls, database writes, changed-file classification, source retrieval, Tree-sitter parsing, repository indexing, dependency resolution, and response construction.

The largest scaling risk is the repository symbol index: after retrieving a recursive repository tree, it may fetch and parse up to 200 unchanged source files, one after another. AST analysis also retrieves the base/head versions of each eligible changed file, sequentially. The endpoint has no overall job deadline or background worker; each GitHub HTTP call has its own timeout, which does not cap the total pipeline duration.

There is a second, independent risk: the pipeline flushes PR and job writes to SQLite before AST and repository-index work, but commits only after that work. The database transaction can therefore remain open while the code performs slow network requests and CPU work, increasing the possibility of SQLite lock contention and a lingering `testimpact.db-journal`.

## Current request flow

```text
Browser: GitHubIntegrationPage
  -> githubService.analyzePullRequest()
  -> POST /analyze-pr (Axios default timeout: 30 seconds)
  -> synchronous FastAPI route: analyze_pull_request()
     -> load registered repository using the request DB session
     -> run_github_pr_pipeline()
        -> GitHub PR metadata, commits, files, diff (sequential)
        -> validate and normalize response data
        -> persist PR, commits, changed files, and analysis-job row; flush
        -> classify changed files
        -> fetch changed source versions and compare AST (sequential)
        -> fetch repository tree; fetch/parse up to 200 unchanged source files
        -> build dependency graph and traversal results
        -> commit database transaction
     -> construct and serialize the full AnalyzePRResponse
  -> HTTP response
  -> on success only: frontend makes a separate GET for imported PR details
```

The frontend's follow-up GET is not part of the `/analyze-pr` processing time; it begins only after the POST succeeds.

## Where the workload runs

| Stage | Code location | Work performed on the request path |
|---|---|---|
| Button submission | [GitHubIntegrationPage.tsx](frontend/src/pages/GitHubIntegrationPage.tsx), [githubService.ts](frontend/src/services/githubService.ts) | Validates the selected repository and PR number, then waits for the POST response. The page has no separate progress-polling request while analysis runs. |
| API route and response | [github.py](app/routers/github.py), `analyze_pull_request()` | Looks up the repository, constructs `GitHubService`, calls the complete pipeline inline, and builds the response model. Only `GitHubServiceError` is translated here; unexpected exceptions can become HTTP 500 responses. |
| GitHub import | [pipeline_orchestrator.py](app/services/pipeline_orchestrator.py), [github_service.py](app/services/github_service.py) | Sequentially requests PR metadata, commits, changed files, and the diff. Commits and files are paginated at 100 items per page. Changed-file retrieval is capped at 300, but commit pagination has no comparable result cap in this service. |
| Validation and normalization | [pipeline_orchestrator.py](app/services/pipeline_orchestrator.py) | Validates the API payload, timestamps, commit SHAs, file statuses, paths, and counts; normalizes and deduplicates changed files. Work grows with the number of returned commits and changed files. |
| Database import and job row | [pipeline_orchestrator.py](app/services/pipeline_orchestrator.py), [github.py](app/models/github.py), [database.py](app/database.py) | Queries or updates the PR, looks up/reuses commits, replaces changed-file relationships, creates a `GitHubAnalysisJob`, and calls `flush()`. These writes happen before classification, AST parsing, and repository indexing. The final `commit()` occurs only after those stages. The configured database is SQLite at `tests/testimpact.db`. |
| File classification | [file_classifier.py](app/services/file_classifier.py) | Normalizes and categorizes each changed file. This is local CPU work, but it runs inline for the request and scales with the changed-file count. |
| Changed-file AST analysis | [ast_analysis.py](app/services/ast_analysis.py), [ast_parsers.py](app/services/ast_parsers.py) | Walks every processed changed file. For each AST-eligible file, it fetches the base and/or head content as required, then parses both versions and compares symbols and imports. Added/deleted files need one version; most modified files need two. The file loop and its source fetches are sequential. |
| Repository symbol index | [dependency_analysis.py](app/services/dependency_analysis.py) | Fetches a recursive Git tree, filters and sorts candidates, then fetches and parses eligible unchanged production files one at a time. The current bounds are 200 files and 1,000,000 bytes per file. This can add up to 200 additional GitHub content requests to one PR analysis. |
| Dependency graph | [dependency_analysis.py](app/services/dependency_analysis.py) | Builds symbol/call lookups, resolves callers and callees, records unresolved relationships, and computes reachability and paths. This is local in-memory work; traversal cost grows with graph size and the number of changed symbols. |
| Response construction | [github.py](app/routers/github.py), [schemas/github.py](app/schemas/github.py) | Builds a response containing changed/processed files, commit SHAs, AST results, graph nodes/edges, warnings, and errors. The response is assembled and returned only after the earlier stages finish. |

## Why this can time out

### Multiple per-call timeouts do not create an overall deadline

`GitHubService` uses synchronous `requests.get()`. Its timeout defaults to 20 seconds and can be overridden with `GITHUB_API_TIMEOUT_SECONDS`. That timeout applies to an individual HTTP call—not to the whole PR pipeline. A request can make many sequential GitHub calls, especially when it retrieves changed-file versions and indexes unchanged repository files. Their durations accumulate.

The frontend Axios client has a separate default timeout of 30 seconds in [api.ts](frontend/src/services/api.ts). The `/analyze-pr` call does not override it in the current `githubService.ts`. Therefore, the browser can stop waiting before the backend completes, even if each individual GitHub request is within its configured timeout. A frontend timeout does not itself cancel the synchronous Python work already underway on the server.

### Repeated source fetches and parsing scale with PR/repository size

- Changed-file retrieval can return up to 300 files. AST analysis only processes eligible files, but may need one or two GitHub content requests per eligible changed file.
- The repository index can add one content request and one parse per selected unchanged production file, up to 200 files. These requests are sequential.
- Tree-sitter parsing and graph construction also run in the API request process; they are not dispatched to a worker.
- The same repository index is rebuilt on each analysis request; the inspected path does not implement a cross-request source/index cache.

The limits bound work, but do not guarantee that the bounded work finishes within the browser's 30-second limit.

### SQLite transaction overlaps slow work

The pipeline flushes PR/commit/file/job changes before AST and repository-index processing, and commits after dependency analysis. This leaves a database transaction open across subsequent GitHub calls and CPU-heavy work. SQLite supports limited concurrent writes, so another write or a second analysis can contend for the lock. This is relevant to observed `database is locked` errors and a persistent `testimpact.db-journal`; the journal is SQLite's rollback/recovery file, not analysis output.

### Error types come from different layers

- A timed-out GitHub HTTP call is converted by `GitHubService` to `GitHubServiceError` with status 503 and detail `GitHub API request timed out`. Timeouts during the initial metadata/commits/files/diff stage propagate to the route as HTTP 503; AST source-fetch failures and repository-index fetch failures are handled as per-file errors or warnings and can instead produce a partial result.
- Invalid timeout configuration can produce HTTP 500 during service initialization.
- Other uncaught database or application exceptions are not converted by the route's `except GitHubServiceError` and may appear as a generic HTTP 500.
- The frontend may show its own timeout message when Axios stops waiting. That does not prove the backend stopped processing.
- `GitHubAnalysisJob` has an ID, status, and creation time, but the inspected routers do not expose a status-polling endpoint or enqueue this job to a worker. The job row is part of the same transaction and is committed at the end of the pipeline.

## What “move the workload to the database” should mean

The database should own **durable state and results**, not GitHub HTTP calls or Tree-sitter computation. SQLite/PostgreSQL are persistence systems; they should not be expected to fetch repository contents or run AST analysis. Moving those operations into SQL would not remove their network/CPU cost and would couple application logic to database-specific code.

A suitable later architecture is:

1. Keep `POST /analyze-pr` short: validate input, create and commit a `QUEUED` job record, and enqueue its ID.
2. Run GitHub fetching, classification, AST parsing, indexing, and graph construction in a separate worker process/service, not in the web request.
3. Persist stage status and final results in the database using short transactions; do not hold a write transaction open while calling GitHub or parsing source.
4. Return `202 Accepted` with a job ID. Add an endpoint to poll job state and retrieve completed results.
5. Add bounded worker concurrency, retry/rate-limit policy, idempotency, and failure recording. If multiple workers or writers are expected, evaluate PostgreSQL rather than using SQLite as a concurrent job store.

This is a design direction only; no worker, queue, endpoint, migration, or code change is included in this document.
