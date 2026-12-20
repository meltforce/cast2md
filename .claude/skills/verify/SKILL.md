---
name: verify
description: Run cast2md's checks before committing — scripts/lint (ruff, migration rules, script tests, package build) and scripts/test (pytest against Postgres + pgvector), scripts/e2e for startup, config, migration, Dockerfile or template changes. Triggers — "verify", "prüf das", "läuft das durch", "kann ich das committen", "run the checks", "before committing". Also reach for it after editing CI or anything under src/cast2md/. Not for a docs-only typo fix.
---

# Verify

The checks are the entry scripts CI runs; run them from the repo root.

```bash
scripts/setup   # toolchain and dependencies, if the SessionStart hook has not run
scripts/lint
scripts/test
scripts/e2e     # for a change to startup, config, migrations, the Dockerfile or templates
E2E_NATIVE=1 scripts/e2e   # the same without the image, where docker build fails (cloud session)
```

- `scripts/test` starts `compose.test.yaml` (pgvector) when
  `TEST_DATABASE_URL` is unset and removes it afterwards; it needs Docker. It
  takes pytest arguments.
- The embedding tests load a model from Hugging Face and skip where it is
  unreachable; report the skips. CI fails instead.
- `scripts/lint` compares new migrations with `origin/main` (`LINT_BASE_REF`
  overrides it), so fetch first.
- `scripts/e2e` builds two images (the working tree and `origin/main`) and runs
  the upgrade test; `E2E_UPGRADE=0` skips the image of `main`.

## What this does not cover

- Transcription, downloads and the workers: the e2e instance runs with
  `SEED_FIXTURES=true`, which keeps workers and scheduler off. For a change
  there, run `docker compose up -d postgres` and `.venv/bin/python -m cast2md
  serve`, add a feed with a Podcasting 2.0 transcript and confirm the episode
  reaches `completed` without an audio download. Never against production.
- RunPod pods and transcription nodes: neither is reachable from CI or a cloud
  session. The `runpod-afterburner` skill has the local procedure.
- A layout change is verified by looking at it.
