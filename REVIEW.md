# Review rules

The review workflow reads this file from `main`. Nobody else reads the code
before it reaches production, so the verdict is the last judgement on it.

## Verdict

`request_changes` when any of these holds; otherwise `approve`.

1. **An acceptance criterion has no test**, or its test does not exercise
   what the criterion states. The PR text lists the criteria; a criterion
   without a matching test is a blocker.
2. **The PR text claims test output it does not show**, or the shown output
   does not come from the tests the PR names.
3. **A migration is not additive.** The previous image must start and work
   against the new schema: no dropped or renamed column or table, no new
   `NOT NULL` column without a default, no changed type, and no `UPDATE` that
   writes a value the previous code does not know (an episode or job status).
   `scripts/check_migrations.py` finds the DDL cases, not the last one.
4. **A new environment variable, volume or port is needed in production but
   not named in the PR text.** The production compose file lives in the homelab
   repo and changes only when the PR says so.
5. **`/api/health` (the deploy check) stops reporting the build SHA in
   `build`**, or reports healthy while the database or the storage path is
   unavailable, or startup gains a network call that can keep the server from
   listening.
6. **A check is weakened**: a test deleted or skipped without a replacement,
   anything under `scripts/` that a check runs, the hooks or deny rules in
   `.claude/settings.json`, or anything under `.github/` loosened.
7. **A secret, token or password is committed**, or logged.
8. **The change is a correctness bug you can name**: a code path that returns
   a wrong result, leaks a resource, or ignores an error the caller depends on.

Style, naming and structure preferences are not blockers. Mention them in the
summary if they matter; do not request changes for them.

## Dependency updates

A PR opened by `renovate[bot]`, whose commits are all by `renovate[bot]` and
whose diff touches only the files `scripts/renovate-only.sh` names, passes the
`review` check without a Claude run. `test`, `lint` and `e2e` still gate it.
Any other file in the diff, or a commit by anyone else, brings the normal
review.

## Summary

The owner reads the summary, not the diff. Write it in plain language:

- what the PR changes, in one or two sentences, as the user of the app sees it
- the verdict and, for `request_changes`, each blocker with file and line and
  what would resolve it
- anything the owner has to do outside this repo (a new variable in the homelab
  repo, a manual database step)
