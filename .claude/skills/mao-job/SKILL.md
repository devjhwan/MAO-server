---
name: mao-job
description: How the main session proposes, confirms and registers MAO work. Use before registering a job, requesting a revision, or creating or rewriting an MAO issue, for any project.
---

# MAO job procedure

Follow these steps in order. Talk to the user in Korean; keep it short and to the point.

## 1. Check before proposing
- Read the code, data and logs that decide the behaviour you are about to change. Do not diagnose or propose from memory or guesses.
- List every case the change touches (states, inputs, errors, edge cases) and show them to the user, so no case is decided silently.
- Verify every tool, command and name you will put in a request (docs or code).
- If the job is of a kind that has a detail skill, load it now:
  - screen or style changes: `mao-ui-change`

## 2. Propose and confirm
- Give one recommendation with its reason, not a survey of options.
- Ask about anything still open one question at a time, each answerable with yes or no.
- Do not register while anything is still ambiguous. The implement session cannot ask.

## 3. Register
- `request`: an English spec containing only what the user confirmed, with the user's own words where they matter. Name files and functions you checked.
- `criteria`: checkable conditions, one line each.
- `light: true` only for changes that cannot break behaviour (wording, docs, styling).
- Use `depends` when jobs touch the same files, so they run in order.
- A job already on staging is changed with `request_revision`, not a new job.
- After registering, add a Korean `summary` of 2-3 sentences (what changes and why) with `PATCH /jobs/{id}`.

## 4. Issues
- Write issue bodies in Korean Markdown, as connected paragraphs; use lists only where a list is needed.
- Sections: `## 배경`, `## 목표`, `## 결정 사항` (current decisions under `###` topics, each with its reason and rejected alternatives), `## 범위 밖`, `## 남은 질문`, `## 관련`.
- Every item under `## 범위 밖` states why it is out of scope.
- When a decision changes, update `## 결정 사항` in place.
- Do not write a change log: the server keeps every body revision and the issue's events.
- `## 관련` lists only links the server does not show: other issues that are not parent or child, outside documents and pull requests. Leave out parent, child and the issue's own jobs.

## 5. Report
- Say what was registered or changed, its job or issue number, and what the user must do (for example, merge a PR that touches a protected path).

## Never
- Print, ask for or store token values. Users give ids only.
- Merge job PRs yourself; the server merges them, the user merges release PRs and protected-path PRs.
