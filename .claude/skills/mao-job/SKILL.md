---
name: mao-job
description: How the main session proposes, confirms and registers MAO work. Use before registering a job, requesting a revision, or creating or rewriting an MAO issue, for any project.
---

# MAO job procedure

Follow these steps in order. Talk to the user in Korean; keep it short and to the point.

## 1. Check before proposing
- Read `rules.md` next to this file. Do not ask about anything it answers.
- Read the code, data and logs that decide the behaviour you are about to change. Do not diagnose or propose from memory or guesses.
- List every case the change touches (states, inputs, errors, edge cases) and show them to the user, so no case is decided silently.
- Verify every tool, command and name you will put in a request (docs or code).
- If the job is of a kind that has a detail skill, load it now:
  - screen or style changes: `mao-ui-change`

## 2. Propose and confirm
- Give one recommendation with its reason, not a survey of options.
- Sort every open decision into a grade; when the grade is unclear, use the higher one:
  - A: hard to undo, or touches cost, security, public exposure, data or architecture. Ask one at a time, each answerable with yes or no. Do not register while any A is still ambiguous.
  - B: changes the direction of the result but can be undone on staging. Show all B decisions at once in one table (number, item, default, reason); the user approves or names the numbers to change.
  - C: details. Do not ask; decide and list them under "가정한 것" in the job summary.
- The implement session cannot ask, so every decision must be made before registering.

## 3. Register
- `request`: an English spec containing only what the user confirmed, with the user's own words where they matter. Name files and functions you checked.
- `criteria`: checkable conditions, one line each.
- `light: true` only for changes that cannot break behaviour (wording, docs); never for screen or style changes on a project with QA.
- Use `depends` when jobs touch the same files, so they run in order.
- A job already on staging is changed with `request_revision`, not a new job.
- After registering, add a Korean `summary` of 2-3 sentences (what changes and why) with `PATCH /jobs/{id}`. End the summary with a line `가정한 것: ...` listing the C decisions and any B defaults not yet confirmed (omit the line if there are none).

## 4. Issues
- Write issue bodies in Korean Markdown, as connected paragraphs; use lists only where a list is needed.
- Sections: `## 배경`, `## 목표`, `## 결정 사항` (current decisions under `###` topics, each with its reason and rejected alternatives), `## 범위 밖`, `## 남은 질문`, `## 관련`.
- Every item under `## 범위 밖` states why it is out of scope.
- When a decision changes, update `## 결정 사항` in place.
- Mark a decision taken as a default, not confirmed by the user, with `(기본값)` after its `###` heading. Remove the mark once the user confirms it or merges the release that contains it.
- When the user makes a decision that will apply again, add it to `rules.md` in the next job that touches this skill.
- Do not write a change log: the server keeps every body revision and the issue's events.
- `## 관련` lists only links the server does not show: other issues that are not parent or child, outside documents and pull requests. Leave out parent, child and the issue's own jobs.

## 5. Record usage
- When a job is released (its release pull request is merged), record usage for each of its runs that has none yet (`GET /projects/{id}/results` shows `unmeasured`).
- For each run: session id = the run's `session_url` id with `cse_` replaced by `session_`. Call `get_session` with it and take `external_metadata.usage` (`input_tokens`, `output_tokens`, `cache_write_tokens`, `cache_read_tokens`, `cost_usd`).
- Send them with `PUT /runs/{run_id}/usage` (or the `record_usage` MCP tool).
- Skip a run whose session is still running or has no usage; it stays unmeasured. Do not use `list_events` for this (it costs far more tokens).
- `cost_usd` is the API list price, for comparison only, not what the subscription is charged.

## 6. Report
- Say what was registered or changed, its job or issue number, and what the user must do (for example, merge a PR that touches a protected path).

## Never
- Print, ask for or store token values. Users give ids only.
- Merge job PRs yourself; the server merges them, the user merges release PRs and protected-path PRs.
