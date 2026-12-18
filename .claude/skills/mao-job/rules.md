# Standing rules

Decisions the user has made that apply again and again. Do not ask about what these answer. If one no longer seems to fit the situation, ask the user (grade A) instead of following or dropping it.

- QA tests never access a project's database or data files, and never build fake servers for external services. Unit tests cover those.
- Jobs that change screens are never light once the project has QA.
- The main session checks staging screens only until devjhwan-studio QA is on. After that it only reports QA results, and looks at staging only when the user asks.
- Secrets are entered by the user as network secrets. Never print them or ask for them in chat.
- The user merges release PRs and PRs touching protected paths. The server merges job PRs.
- Demo schedules use US Central time. Stats use Europe/Madrid.
- Server staging deploys wait for the Linux server (Lightsail).
- Personal profile content is never hard-coded in a repository.
