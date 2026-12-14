# Contributing

## Workflow

The repository is trunk-based. `main` is the only long-lived branch and stays releasable.

1. Branch from an up-to-date `main`.
2. Keep the branch short-lived: merge within a day or two, in one PR that does one thing.
3. Rebase onto `main` to pick up changes. Force-push only your own branch, with `--force-with-lease`.
4. Open a PR into `main` once the hooks and `uv run pytest` pass. Squash-merge it; the squash commit message follows the commit rules below.
5. Delete the branch after merging.

There is no `staging` or `develop` branch and no shared environment: each team member runs the pipeline on their own machine, with their own `.env` and `data/`. What the team shares is the code and `configs/` in git; a released dataset records the commit and config it was built from in its dataset card.

Never push directly to `main` and never force-push it.

## Branch names

Use `<type>/<short-description>`, lowercase and hyphen-separated, with the same types as commits.

```text
feat/generation-cache
fix/glossary-reverse-match
docs/pipeline-overview
```

## Commit messages

Use [Conventional Commits](https://www.conventionalcommits.org/): `<type>(<scope>): <description>`.

- English, imperative, lowercase, no trailing period, at most 72 characters in the subject.
- Scope is the package or area: `generation`, `validation`, `calibration`, `inference`, `runs`, `config`, `docs`, `docker`.
- One logical change per commit. Add a body when the why is not obvious.
- Mark a breaking change with `!` after the scope and a `BREAKING CHANGE:` footer.
- Reference issues in a footer: `Refs: #12`, `Closes: #12`.

| Type | Use for |
|---|---|
| `feat` | New behavior |
| `fix` | Bug fix |
| `refactor` | Code change with no behavior change |
| `perf` | Performance change |
| `test` | Tests only |
| `docs` | Documentation only |
| `style` | Formatting only |
| `chore` | Tooling, dependencies, config housekeeping |

```text
feat(generation): add glossary lookup
fix(generation)!: key the cache on glossary version

BREAKING CHANGE: existing cache entries no longer match and are recomputed.
```

The `commit-msg` hook enforces the format.

## Pull requests

Fill in [.github/pull_request_template.md](.github/pull_request_template.md). Mark each validation claim Verified, Inferred or Not verified. A PR that changes a threshold, model or prompt version states it under config changes, because it invalidates cached signals and calibration.

## Progress log

[PROGRESS.md](PROGRESS.md) records landed work, newest entry first. Keep only the 10 most recent entries; delete the oldest when adding the eleventh, since git history keeps everything older.

Each entry is a heading and one table with a row per commit. The commit already names its files, so the table names the commit and says what changed and why.

```markdown
### YYYY-MM-DD HH:MM UTC+07:00 — Short title

| Commit | Change |
|---|---|
| `abc1234` feat(translation): add glossary lookup | Crop and disease names translate consistently |

Check: `uv run pytest` passed.
```

## Blockers

Record an unresolved blocker in `BLOCKERS.md` (status, what blocks, impact, next action) only after meaningful attempts, and remove it once resolved.
