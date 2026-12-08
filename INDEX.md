# INDEX

Map of the repo for agents: read this first, then grep. One line per file: `path` - purpose.
Skipped: `__init__.py`, `.gitignore`, venvs, worktrees, caches, `data/` (SQLite DB at runtime).

## Root

- `README.md` - Korean user doc: run, auth (scopes, token kinds), CORS, v1 -> v2 migration and upgrade, tests, code layout, API compatibility, cloud deploy (Litestream/R2, Render setup and secrets, CI, local data move), API tables (projects, workflows, tasks, requests, events, tokens), error format.
- `pyproject.toml` - package `mao-server` 0.3.0 (fastapi, uvicorn; dev: pytest, httpx; packages found by `board*` include), `mao-server` script, pytest `pythonpath = tests`.
- `render.yaml` - Render Blueprint: one Docker web service (starter, frankfurt, main, `autoDeployTrigger: checksPass`), 1 GB disk at `/data`, `/health` check, `MAO_AUTH=on`, `MAO_DB_PATH`, secrets `sync: false`.
- `Dockerfile` - python:3.13-slim image with `board/`, `deploy/` and a pinned Litestream binary, `/data` volume, healthcheck on `/health`, no `USER` (starts as root), entrypoint `deploy/entrypoint.sh`.
- `docker-compose.yml` - `mao-server` service on host loopback port, `mao-data` volume.
- `.dockerignore` - sends only `board/` and `deploy/` to the Docker build.
- `.gitattributes` - LF line endings, binary types.

## deploy/ (image runtime)

- `deploy/entrypoint.sh` - container entrypoint: as root, creates and chowns the `MAO_DB_PATH` dir to `mao` only if its physical path is under `/data` (else warns), and runs everything via `setpriv` as `mao` (non-root start: no chown/drop); `python -m board`, or Litestream restore + `replicate -exec` when `LITESTREAM_REPLICA_URL` is set; arguments replace the command.
- `deploy/litestream.yml` - Litestream config for the DB replica (Cloudflare R2), all values from env.

## .github/

- `.github/workflows/ci.yml` - one `test` job on PR and main push (Render builds and deploys).

## board/ (FastAPI app)

- `board/main.py` - `create_app(db_path)`: startup (migrate v1 -> v2, inbox, `retire_start_approval`), auth settings check (`MAO_AUTH=on` installs the auth middleware), CORS middleware outside auth when `MAO_CORS_ORIGINS` is set, wires routers (workflows, tasks, events, projects, auth), `app.state.auth_on`, ApiError handler, `/health`, lifespan with the housekeeping sweep (`purge_tool_events`).
- `board/__main__.py` - `main()`: runs uvicorn with config HOST/PORT (`python -m board`).

## board/auth/ (bearer-token auth, MAO_AUTH=on)

- `board/auth/middleware.py` - `install` (HTTP middleware), `PUBLIC_PATHS`, `is_public`, `required_scope`, 401/403 bodies with `WWW-Authenticate: Bearer`.
- `board/auth/service.py` - `SCOPES`, `check_settings`/`check_admin_available` (startup RuntimeErrors), `hash_token`, `create_token` (scope + kind), `revoke_token`, `name_taken`, `get_token`/`list_tokens` (no hash), `LastUsed` (60 s `last_used_at` throttle), `authenticate` (incl. `MAO_ADMIN_TOKEN` as human `admin-env`).
- `board/auth/context.py` - `Principal` (name, scope, kind), the `principal` contextvar (`current()`), `is_human`, `require_human` (403 HUMAN_REQUIRED; no check with auth off).
- `board/auth/api.py` - routes `POST/GET /auth/tokens`, `DELETE /auth/tokens/{id}` (TOKEN_NAME_TAKEN, TOKEN_NOT_FOUND), `GET /auth/whoami`.
- `board/auth/models.py` - `TokenCreate` (name, scope, kind), `TokenInfo`, `TokenCreated` (+ plaintext `token`), `WhoAmI`.

## board/core/ (shared infrastructure)

- `board/core/config.py` - env settings (`MAO_DB_PATH`, `MAO_HOST`, `MAO_PORT`, `MAO_AUTH`, `MAO_ADMIN_TOKEN`, `MAO_CORS_ORIGINS` + `cors_origins`, `MAO_MAX_ACTIVE_WORKFLOWS`, `MAO_MAX_ACTIVE_PER_REPO`, `MAO_STALE_SECONDS`, `MAO_LEAD_LOST_SECONDS`, `MAO_TOOL_EVENT_RETENTION_DAYS`, `MAO_SWEEP_SECONDS`), field byte limits, criteria count bounds.
- `board/core/db.py` - SQLite `SCHEMA` v2 (projects, project_repos, workflows, workflow_depends, workflow_repos, criteria, tasks, requests, events, task_aliases, counters, api_tokens), `SCHEMA_VERSION`, `is_v1`, `create_schema`, `Database` (a new DB gets the schema; a v1 DB is left to migrate).
- `board/core/migrations.py` - `migrate(db)`: v1 task board -> v2 workflows in one transaction (`v1_` tables kept, legacy `<KEY>-W1` workflows, events copied); refuses user_version 0; `repo_name`.
- `board/core/deps.py` - request dependencies: `read`/`write` transactions, `Actor` from the X-Actor header.
- `board/core/errors.py` - `ApiError` rendered as `{"error": {code, message, field?}}`.
- `board/core/fields.py` - validated pydantic field types (`text`, `text_list`, byte limits, one-line, absolute paths, ids, workflow/task/request fields, `Artifacts` = paths, URIs or commit SHAs).
- `board/core/models.py` - request model bases `Strict` (no extra fields) and `Patch`.
- `board/core/helpers.py` - service helpers: `ph`, `dumps`, `check_version`, `set_columns`, `truncate_bytes`.
- `board/core/clock.py` - `utcnow`/`now`/`fmt_time`; call via module so tests can patch.

## board/events/ (activity history)

- `board/events/service.py` - `record` (token = authenticated principal), `diff`, `list_events`, `last_event_at`, `record_tool` (hook tool calls, target cut), `purge_tool_events` (retention).
- `board/events/models.py` - `Event`, `ToolEvent`, `Subject`.
- `board/events/api.py` - routes `GET /events`, `GET /workflows/{id}/events`, `POST /events/tool` (core/auth imports only, so no import cycle).

## board/projects/

- `board/projects/api.py` - routes `/projects` CRUD.
- `board/projects/service.py` - project CRUD with repos (`write_repos`, `add_repo`, `repos`), human-only goal/strategy/feedback, `require_project`, `get_project` (+ workflow counts), project events.
- `board/projects/models.py` - `Repo`, `ProjectCreate`, `ProjectPatch`, `Project`.
- `board/projects/inbox.py` - reserved read-only `inbox` project (key INBOX): `ensure_inbox`, `check_not_reserved`.

## board/workflows/

- `board/workflows/state.py` - `load`, `require_open`, `bump`, `set_state` (records the event), `ACTIVE`/`TERMINAL`, criteria count check, `check_capacity` (total and per repo), `check_depends_done`, `check_can_activate`, `sync_waiting` (in_progress <-> awaiting_human).
- `board/workflows/service.py` - create/get/list/update, `transition` (start, hold, resume, submit_verification, abandon), `put_criteria`, `claim_criterion`, `review_criterion` (reviewer must be seen: `REVIEWER_NOT_SEEN`), `set_lead`, `heartbeat` (binds `lead_hook_session_id`), `set_repo`, `repo_merged`, `risks` (review_rejected, tasks_added, tasks_edited, stale, lead_lost only in in_progress).
- `board/workflows/requests.py` - requests (inbox): `create` (question, repo, criteria_change), `insert` (verification), `resolve` (decisions, human-only and verbatim rules, approval effects), `escalate`, `withdraw_all`, `list_requests`, `retire_start_approval` (startup cleanup of old approval rows).
- `board/workflows/models.py` - `WorkflowCreate`, `WorkflowPatch`, `Transition`, `LeadIn`, `CriteriaPut`, `Claim`, `Review`, `RepoPatch`, `RepoMerged`, `RequestCreate`, `Resolve`, `Request`, `Criterion`, `Risk`, `WorkflowSummary`, `Workflow`.
- `board/workflows/api.py` - routes `/workflows*` (incl. criteria, lead, heartbeat, repos, tasks and requests under a workflow), `/requests*`.

## board/tasks/

- `board/tasks/api.py` - routes `GET /tasks`, `GET/PATCH /tasks/{id}`, `POST /tasks/{id}/state`, `GET /tasks/{id}/history`.
- `board/tasks/service.py` - `create_task` (planned vs added, reason), `update_task` (edited, reason, move), `change_state` (one in progress, note, block with request escalation, cancel).
- `board/tasks/models.py` - `TaskCreate`, `TaskPatch`, `TaskStateChange`, `Task`.
- `board/tasks/queries.py` - `hydrate`, `load`, `get_task`, `workflow_tasks`, `list_tasks`, `counts`, `plan_started`.
- `board/tasks/ids.py` - `<KEY>-<n>` allocation per project key (`allocate`), case-insensitive/alias lookup (`resolve`).

## docs/design/ (Korean design notes)

- `docs/design/workflow-model.md` - workflow data model and API (redesign phase 1): schema v2, states and transitions, criteria, requests, tasks, events, tokens, v1 -> v2 migration.
- `docs/design/deploy.md` - current cloud deploy spec (Render): SQLite disk + Litestream, in-server bearer tokens (scopes, /auth API), CORS, TLS, secrets, CI/CD, local data move, decisions Q1-Q5.
- `docs/design/task-ids.md` - current task ID rules: project `key`, per-key `<KEY>-<n>` numbering, inbox, ID resolution and old-ID aliases.

## scripts/

- `scripts/backup_db.py` - `backup(src, dst)`/`main`: consistent SQLite copy via the backup API (safe while running), integrity-checked, `python scripts/backup_db.py SRC DST`.
- `scripts/test_changed.py` - run pytest only for board domains changed vs a base branch (`import_graph`, `select`, `changed_files`, `main`).

## tests/ (pytest over HTTP TestClient)

- `tests/board_fixtures.py` - fixtures `client`, `server_url` (real server thread), `clock`; copied by Multi-Agent-Orchestration.
- `tests/conftest.py` - imports the fixtures from board_fixtures.
- `tests/helpers.py` - HTTP helpers `make_wf`, `running_wf`, `transition`, `make_task`, `tstate`, `ask`, `resolve`, `get_wf`, `get`, `history`, `error`, `parse`; `WF`, `CRITERIA`.
- `tests/auth/test_auth.py` - MAO_AUTH off/on: public paths, 401/403, scope map, admin env token, principal, token kinds and human-only actions, hashed storage, last_used_at throttle, startup RuntimeErrors.
- `tests/auth/test_cors.py` - MAO_CORS_ORIGINS: preflight without token, unlisted origin, CORS headers on 401/403, empty env, `*` RuntimeError.
- `tests/auth/test_event_token.py` - events carry the token name with auth on, null with auth off.
- `tests/auth/test_tokens_api.py` - `/auth/tokens` create/list/revoke, `/auth/whoami` on and off.
- `tests/core/test_deps.py` - a failed `write` transaction leaves no changes.
- `tests/core/test_migration.py` - v1 -> v2 startup migration (projects and repos, legacy workflows, task mapping, events, aliases, numbering, rollback, version 0 refused).
- `tests/core/v1_schema.sql` - the v1 task-board schema used by the migration tests.
- `tests/core/test_legacy_data.py` - a DB upgraded from the task board: legacy workflow, `legacy`/`former_ids`, old-ID lookups, read-only, numbering.
- `tests/core/test_deploy_render.py` - `load_yaml` (block YAML subset); render.yaml service/disk/env/secrets, ci.yml, README lists the Render secrets.
- `tests/core/test_packaging.py` - Dockerfile/.dockerignore/compose agree with code and pyproject; every board/ subpackage packaged; Litestream pin, entrypoint branches, env-only litestream.yml.
- `tests/events/test_events.py` - tool events from hooks, target cut, validation, workflow event paging, retention purge.
- `tests/projects/test_projects.py` - project CRUD with repos, validation, keys, workflow counts, inbox.
- `tests/tasks/test_tasks.py` - task create/order/insert, planned vs added, edits with reasons, one in progress, done note, cancel, block with request escalation.
- `tests/workflows/test_workflows.py` - workflow create/list/patch, depends cycles, start without approval, hold/resume, verification, abandon, criteria claim/review (reviewer seen), caps, awaiting_human, lead heartbeat and hook session binding, repo branch/merge records, risks.
- `tests/workflows/test_start_approval_cleanup.py` - startup cleanup of old `awaiting_approval` / `interpretation` rows (draft, withdrawn, idempotent).
- `tests/workflows/test_requests.py` - questions, inbox listing, repo requests, criteria changes (human-only, applied), withdraw, events.
- `tests/scripts/test_backup_db.py` - backup of a live WAL DB opens with all tables and boots the board; replace, error exits.
- `tests/scripts/test_test_changed.py` - domain selection in scripts/test_changed.py.
