# Implementation status

## Current phase

Phase 0 — preserve and characterize.

## Completed

- Verified the audited legacy commit and dirty-file status.
- Recorded and rechecked dirty-file SHA-256 hashes before and after worktree creation.
- Created isolated worktree `/root/src/spreadfinder-paper-v2`.
- Created branch `feature/earnings-paper-v2` from the audited commit.
- Added source-only legacy characterization tests.
- Accepted ADR 0001 and documented the initial threat model.

## Commit hashes

- Base: `654a342eb1aebc2feff285e5c69d2072edbb86dd`
- Phase commits: updated after each successful phase.

## Verification commands

```bash
python3 -m unittest discover -s v2/tests/legacy -v
git -C /options status --short
sha256sum /options/static/styles.css /options/watchlist.csv
```

## Known failures

- The legacy virtual environment is broken and is intentionally not repaired.
- No external earnings feed is eligible or tested.
- No external broker account or entitlement is tested.

## External blockers

- Confirmed automated earnings provider subscription/credentials.
- Owner-created Alpaca paper account, options approval, account allowlist, and keys.
- Explicit external paper-canary authorization. External paper transmission remains disabled.

## Decisions that must not be silently revisited

- Live execution is prohibited; no live endpoint or mode may be added.
- `/options` and its dirty files remain untouched.
- PostgreSQL is the v2 source of truth; no other application's database is reused.
- Estimated, conflicting, unknown, stale, superseded, and during-market events are ineligible.
- LLMs and opaque legacy scores cannot control trading decisions.
- Strategy/risk/management versions are immutable after use.

## Next exact action

Create the reproducibly locked Python 3.12 package, PostgreSQL schema/migrations,
Decimal spread domain, durable job leasing model, and Compose environment.
