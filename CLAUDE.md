# cast2md — podcast transcription service

Downloads podcast episodes via RSS and produces transcripts. Publisher and
Pocket Casts transcripts are fetched first; audio is transcribed only when
neither exists. A server with remote transcription nodes and optional RunPod
GPU pods. Subsystem notes load on demand from the nested `CLAUDE.md` files
under `src/cast2md/` and the `runpod-afterburner` skill.

`scripts/setup`, `scripts/test`, `scripts/lint` and `scripts/e2e` are the
checks; CI, the hooks in `.claude/settings.json` and sessions call only these.
A cloud session reaches neither production nor the preview, transcription
nodes or RunPod.

## Gotchas

- `docker-compose.yml` is the dev stack (builds from the checkout, publishes
  Postgres on 5432); `compose.example.yml` is the public template.
  `compose.test.yaml` and `compose.e2e.yaml` belong to the scripts. Production
  runs the compose file of the homelab repo (`docker/stacks/cast2md/`).
- **Never test against production.** Restarts disrupt workers, nodes and job
  state. Dev runs from the checkout on the Macs: `uv sync --extra dev`,
  `docker compose up -d postgres`, `.venv/bin/python -m cast2md serve`.
  Dev `DATABASE_URL` points at `localhost:5432`, production at `postgres:5432`.
- **Test the API through its URL**, not through `ssh … curl localhost`, which
  bypasses the reverse proxy.
- **`trash/` does not restore.** Deleting a feed moves files there and deletes
  the DB records; entries older than 30 days are removed on startup.
- **iTunes resolution runs before validation** in `api/feeds.py:create_feed()`.
  Reordering breaks Apple Podcasts URLs and no RSS-URL test fails.
- `DELETE /api/episodes/{id}/audio` refuses on an episode without a transcript.
- Re-transcription has no UI; `/api/queue/.../retranscribe` is the path.
- A merge to `main` deploys through `deploy.yml` and `pipeline-deploy`
  (homelab), which waits up to 120 s for `/api/health` inside the container to
  report the full commit SHA in `build`. `/healthz` reports the SHA without
  checking database and storage.
- `SEED_FIXTURES=true` (preview, `scripts/e2e`) fills an empty database from
  `src/cast2md/fixtures.py` and keeps workers and scheduler off.
- **The test suite empties its database.** It reads `TEST_DATABASE_URL` only;
  `scripts/test` provides one.
- RunPod pods install cast2md from GitHub (`services/pod_setup.py`,
  `deploy/afterburner/afterburner.py`), so the repo has to stay public.
- **Release:** merge a PR that bumps `version` in `pyproject.toml`, then push
  the tag of the same name. `release.yml` refuses a tag that differs, builds
  the ghcr.io image and publishes to PyPI, which rejects duplicates.
- `docs.yml` publishes `docs/` to https://cast2md.meltforce.org, including
  pages that are missing from the nav.
- Run the `verify` skill before committing a change to code or CI.

## Git

GitHub `meltforce/cast2md` is canonical. Work on a `claude/*` branch, open a
PR from the template, ready for review and not as a draft (GitHub does not
auto-merge a draft), and enable auto-merge (squash) when opening it; it merges
once `test`, `lint`, `e2e` and `review` are green, and a merge deploys to
production without a further step. A deploy restarts the server and returns
running jobs to the queue. No push to `main`. Stage paths explicitly, never
`git add -A` — parallel sessions share this checkout.

Every push to a `claude/*` branch is deployed to the preview
(https://knox.coydog-fence.ts.net:8000/, tailnet only, fixture data); the
result is a comment on the PR and in `gh run list --workflow preview.yml`.
Once the preview of a push is live, write its URL into the chat with what to
look at there, and remind the owner to check it before the PR merges: they
do not open it on their own.

A PR that needs a new variable, volume or port in production names it in the
PR text, because the production compose file lives in the homelab repo. A
rollback (`gh workflow run deploy.yml -f sha=<earlier main sha>`) resets only
the image, so the previous image has to start on the new schema.

## Handoffs

A cloud session that cannot finish a task itself (it needs the tailnet, the
homelab repo or production) proposes a handoff to the owner: an issue in the
private repo `meltforce/handoffs`, whose `AGENTS.md` holds the protocol. This
repo is public, so the content goes into no issue, PR or commit here. In Claude
Code, attach that repo only after the work is verified and pushed: a second
repo stops the hooks and permission rules in `.claude/settings.json` from
loading.

## Documents

Do not write documentation that restates the code. Reasoning goes into the
commit message, or into a comment next to the code when a later reader would
otherwise undo the change. Everything written into the repo is English.
