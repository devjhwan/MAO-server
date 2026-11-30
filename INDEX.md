# INDEX

Map of the repo for agents: read this first, then grep. One line per file: `path` - purpose.
Skipped: `__init__.py`, `.gitignore`, venvs, worktrees, caches, `data/` (SQLite DB at runtime).

## Root

- `README.md` - Korean user doc: run, migrations, tests, code layout, API compatibility, cloud deploy (Litestream/R2, Oracle VM + Caddy, secrets, local data move), Project/Task fields, endpoints, status transitions, status/transition definitions API, claim-next, leases, review stage, error format.
- `pyproject.toml` - package `mao-server` (fastapi, uvicorn; dev: pytest, httpx; packages found by `board*` include), `mao-server` script, pytest `pythonpath = tests`.
- `Dockerfile` - python:3.13-slim image with `board/`, `deploy/` and a pinned Litestream binary, `/data` volume, healthcheck on `/health`, entrypoint `deploy/entrypoint.sh`.
- `docker-compose.yml` - `mao-server` service on host loopback port, `mao-data` volume.
- `.dockerignore` - sends only `board/` and `deploy/` to the Docker build.
- `.gitattributes` - LF line endings, binary types.

## deploy/ (image runtime and VM deploy files)

- `deploy/entrypoint.sh` - container entrypoint: `python -m board`, or Litestream restore + `replicate -exec` when `LITESTREAM_REPLICA_URL` is set; arguments replace the command.
- `deploy/litestream.yml` - Litestream config for the DB replica (Cloudflare R2), all values from env.
- `deploy/compose.vm.yml` - Oracle VM compose: one GHCR image container on 127.0.0.1:8000, `mao-data` volume, `MAO_AUTH=on`, secrets from VM-only `.env`.
- `deploy/vm-deploy.sh` - runs on the VM (CI deploy or rollback): pull IMAGE, back up the DB, compose down then up, wait for healthy.
- `deploy/Caddyfile` - VM Caddy: Let's Encrypt TLS for `{$MAO_DOMAIN}`, proxy to 127.0.0.1:8000.

## .github/

- `.github/workflows/ci.yml` - tests on PR and main push; main push only: multi-arch (amd64+arm64) image to GHCR, SSH deploy to the Oracle VM via `deploy/vm-deploy.sh`, HTTPS `/health` check.

## board/ (FastAPI app)

- `board/main.py` - `create_app(db_path)`: startup (schema, inbox, keys, migrations, status seed/check, reconcile), auth settings check (`MAO_AUTH=on` installs the auth middleware), CORS middleware outside auth when `MAO_CORS_ORIGINS` is set, wires routers (tasks, workflow, projects, statuses, auth), `app.state.auth_on`, ApiError handler, `/health`, lifespan with lease sweep loop (`_sweep`).
- `board/__main__.py` - `main()`: runs uvicorn with config HOST/PORT (`python -m board`).

## board/auth/ (bearer-token auth, MAO_AUTH=on)

- `board/auth/middleware.py` - `install` (HTTP middleware), `PUBLIC_PATHS`, `is_public`, `required_scope`, 401/403 bodies with `WWW-Authenticate: Bearer`.
- `board/auth/service.py` - `SCOPES`, `check_settings`/`check_admin_available` (startup RuntimeErrors), `hash_token`, `create_token`, `revoke_token`, `name_taken`, `get_token`/`list_tokens` (no hash), `LastUsed` (60 s `last_used_at` throttle), `authenticate` (incl. `MAO_ADMIN_TOKEN` as `admin-env`).
- `board/auth/context.py` - `Principal` and the `principal` contextvar (`current()`).
- `board/auth/api.py` - routes `POST/GET /auth/tokens`, `DELETE /auth/tokens/{id}` (TOKEN_NAME_TAKEN, TOKEN_NOT_FOUND), `GET /auth/whoami`.
- `board/auth/models.py` - `TokenCreate` (name one line <=64B, scope), `TokenInfo`, `TokenCreated` (+ plaintext `token`), `WhoAmI`.

## board/core/ (shared infrastructure)

- `board/core/config.py` - env settings (`MAO_DB_PATH`, `MAO_HOST`, `MAO_PORT`, `MAO_PROJECT_KEYS`, `MAO_LEASE_SWEEP_SECONDS`, `MAO_REVIEW_MAX_REJECTIONS`, `MAO_ESCALATION_ASSIGNEE`, `MAO_STATUS_DEFAULTS`, `MAO_AUTH`, `MAO_ADMIN_TOKEN`, `MAO_CORS_ORIGINS` + `cors_origins` parser), field byte limits, lease bounds, status limits.
- `board/core/db.py` - SQLite `SCHEMA` (tasks, task_depends, task_events, projects, task_aliases, statuses, transitions, counters, api_tokens), `_add_event_token` (task_events.token on old DBs) and `Database` (connections, transactions).
- `board/core/migrations.py` - startup data migrations by `PRAGMA user_version`; `migrate(db)` renames legacy TK- ids to `<KEY>-<n>`.
- `board/core/deps.py` - request dependencies: `read`/`write` transactions, `Actor` from the X-Actor header.
- `board/core/errors.py` - `ApiError` rendered as `{"error": {code, message, field?}}`.
- `board/core/fields.py` - validated pydantic field types (`text`, `text_list`, byte limits, one-line, absolute paths, artifact refs, project key).
- `board/core/models.py` - request model bases `Strict` (no extra fields) and `Patch`.
- `board/core/helpers.py` - service helpers: `ph`, `dumps`, `check_version`, `set_columns`, `truncate_bytes`.
- `board/core/clock.py` - `utcnow`/`now`/`fmt_time`; call via module so tests can patch.

## board/projects/

- `board/projects/api.py` - routes `/projects` CRUD.
- `board/projects/service.py` - project CRUD logic, `require_project`, `get_project`.
- `board/projects/models.py` - `ProjectCreate`, `ProjectPatch`, `Project`.
- `board/projects/keys.py` - `derive_key`, `parse_project_keys`, `backfill_keys` for projects created before `key`.
- `board/projects/inbox.py` - reserved read-only `inbox` project (key INBOX): `ensure_inbox`, `check_not_reserved`.

## board/statuses/ (task statuses and transitions)

- `board/statuses/api.py` - routes `/statuses` and `/transitions` CRUD, `POST /statuses/reset`.
- `board/statuses/models.py` - `Kind`, `Rule` enums, `RULE_KINDS`, `StatusCreate`/`StatusPatch`/`Status`, `TransitionCreate`/`TransitionPatch`/`Transition`, `StatusReset`, `StatusDefaults` (defaults file).
- `board/statuses/service.py` - `StatusSet` (kinds/defaults read per transaction), `check_*` definition checks (ApiError), `insert_status`, `insert_transition`, `find_transition`, status/transition CRUD (default switching, delete checks), `seed_statuses`, `reset_statuses`, `check_task_statuses`.
- `board/statuses/defaults.json` - default 6 statuses and 9 transitions seeded into an empty DB (`MAO_STATUS_DEFAULTS`).

## board/tasks/

- `board/tasks/api.py` - routes `/tasks` CRUD, `/tasks/{id}/history`, `/events`, `/board`.
- `board/tasks/service.py` - create/update/delete tasks (project resolution, depends/dependents).
- `board/tasks/models.py` - `Priority` enum; `TaskCreate`, `TaskPatch`, `Task` (`status_kind`), `Board` (status id -> tasks), `Event`.
- `board/tasks/queries.py` - reading tasks by status kind: `effective_priorities`, `hydrate` (`status_kind`), `load`, `list_tasks` (`status`/`kind` filters), `board` (one column per status).
- `board/tasks/graph.py` - dependency writes and validation (cycles, same project), waiting invariant by status kind: `sync_waiting`, `sync_dependents`, `reconcile`.
- `board/tasks/ids.py` - `<KEY>-<n>` allocation per project key (`allocate`), case-insensitive/alias lookup (`resolve`, `resolve_many`).
- `board/tasks/events.py` - change history: `record` (token = authenticated principal name from `board.auth.context`), `task_history`, `list_events`.

## board/workflow/ (status changes, review, claims, leases)

- `board/workflow/api.py` - routes `/tasks/claim-next`, `/tasks/{id}/status`, `/tasks/{id}/heartbeat`.
- `board/workflow/service.py` - `change_status` (transitions table, kind checks K2-K6/K13, rules review_gate/approve/reject/resubmit), `_escalate_rejections` (circuit breaker), `claim_next`, `expire_leases` (runs with no principal: null token), `heartbeat`, `new_lease`.
- `board/workflow/models.py` - `StatusChange`, `ClaimRequest`, `HeartbeatRequest`, `Lease`.

## docs/design/ (Korean design notes)

- `docs/design/deploy.md` - cloud deploy design: SQLite volume + Litestream, in-server bearer tokens (scopes, /auth API), CORS, TLS, secrets, CI/CD, local data move, steps.
- `docs/design/statuses.md` - proposal: user-defined task statuses and transitions (status kinds).
- `docs/design/task-ids.md` - design of per-project task IDs `<KEY>-<n>`, inbox project, TK- migration.

## scripts/

- `scripts/backup_db.py` - `backup(src, dst)`/`main`: consistent SQLite copy via the backup API (safe while running), integrity-checked, `python scripts/backup_db.py SRC DST`.
- `scripts/test_changed.py` - run pytest only for board domains changed vs a base branch (`import_graph`, `select`, `changed_files`, `main`).

## tests/ (pytest over HTTP TestClient)

- `tests/board_fixtures.py` - fixtures `client`, `server_url` (real server thread), `clock`; copied by Multi-Agent-Orchestration.
- `tests/conftest.py` - imports the fixtures from board_fixtures.
- `tests/helpers.py` - HTTP helpers `make`, `status`, `claim`, `get`, `history`, `error`, `parse`.
- `tests/auth/test_auth.py` - MAO_AUTH off/on: public paths, 401/403, scope map, admin env token, principal, hashed storage, last_used_at throttle, startup RuntimeErrors.
- `tests/auth/test_cors.py` - MAO_CORS_ORIGINS: preflight without token, unlisted origin, CORS headers on 401/403, empty env, `*` RuntimeError.
- `tests/auth/test_event_token.py` - task_events.token: token name in history and /events with auth on, null for auth off and lease sweep, old DB gains the column.
- `tests/auth/test_tokens_api.py` - `/auth/tokens` create/list/revoke (201 shape, 409, 422, 404, revoked -> 401, non-admin 403), `/auth/whoami` on and off.
- `tests/core/test_migration.py` - TK- to `<KEY>-<n>` startup migration (history, aliases, rollback, idempotence).
- `tests/core/test_deploy_vm.py` - ci.yml triggers/main-only jobs/secret names, compose.vm.yml (one loopback instance, auth on), Caddyfile, vm-deploy.sh order with fake `docker`, README lists the CI secrets.
- `tests/core/test_packaging.py` - Dockerfile/.dockerignore/compose agree with code and pyproject; pyproject packages every board/ subpackage; pinned Litestream, entrypoint branches (run with fake `python`/`litestream`), env-only litestream.yml.
- `tests/projects/test_projects.py` - project CRUD, validation, task scoping, project-aware claims.
- `tests/projects/test_project_keys.py` - project key rules, startup backfill, inbox project.
- `tests/statuses/test_api.py` - `/statuses` and `/transitions` CRUD, every 5.6 error code, default switch, cascade delete.
- `tests/statuses/test_reset.py` - `POST /statuses/reset`: restores the defaults, 409 STATUS_IN_USE, invalid file, tasks untouched.
- `tests/statuses/test_seed.py` - status/transition seeding, invalid defaults files, unknown task statuses at startup, `StatusSet`, checks.
- `tests/tasks/test_tasks.py` - task CRUD, list filters, board, field validation.
- `tests/tasks/test_task_ids.py` - lowercase IDs and old-ID aliases across endpoints.
- `tests/tasks/test_task_numbering.py` - per-key numbering, inbox fallback, concurrent creates.
- `tests/tasks/test_status_kinds.py` - tasks with DB statuses: `status_kind`, new ready default, `?status=`/`?kind=` filters, dynamic board, dependency sync.
- `tests/tasks/test_priority_dependents.py` - priority field/filter/sort, creating a task via `dependents`.
- `tests/workflow/test_workflow.py` - WAITING/PAUSED, claim-next, dependents, history events.
- `tests/workflow/test_review.py` - review stage, reviewer claims, rejections, escalation.
- `tests/workflow/test_lease.py` - lease claim/heartbeat/expiry/fencing, artifacts.
- `tests/workflow/test_custom_transitions.py` - custom statuses/transitions: active->active lease, missing transition, 2nd ready claim, expiry to ready default, custom reject, 2nd done status.
- `tests/workflow/test_concurrency.py` - simultaneous claims and status changes on a real server.
- `tests/scripts/test_backup_db.py` - backup of a live WAL DB opens with all tables and boots the board; replace, error exits.
- `tests/scripts/test_test_changed.py` - domain selection in scripts/test_changed.py.
