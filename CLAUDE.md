# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

Single-file Python CLI tool (`migrate.py`) that migrates GitLab project metadata to GitHub: labels, milestones, issues (with comments), and open merge requests (as draft PRs). It shells out to `glab` (GitLab CLI) and `gh` (GitHub CLI) for all API calls — there are no HTTP client libraries or API tokens handled directly.

## Running

```bash
# Dry run (preview only, no changes)
python3 migrate.py \
  --gitlab-project mygroup/myrepo \
  --gitlab-host gitlab.example.com \
  --github-repo myorg/myrepo \
  --dry-run

# Real migration
python3 migrate.py \
  --gitlab-project mygroup/myrepo \
  --gitlab-host gitlab.example.com \
  --github-repo myorg/myrepo

# Selective: skip specific steps (labels, milestones, issues, mrs, comments)
python3 migrate.py ... --skip labels milestones mrs
```

Requires Python 3.12+, `glab` (authenticated), and `gh` (authenticated).

## Architecture

Everything is in `migrate.py` — no packages, no dependencies beyond the standard library.

**Execution flow** (in order, each skippable via `--skip`):
1. `migrate_labels` — fetches GitLab labels, creates them via `gh label create`
2. `migrate_milestones` — returns `milestone_map` (title → GitHub milestone number) used by step 3
3. `migrate_issues` — returns `iid_map` (GitLab iid → GitHub issue number) used by step 5
4. `migrate_open_mrs` — creates draft PRs via `gh pr create`
5. `migrate_comments` — if `iid_map` is empty (comments-only rerun), rebuilds it by parsing `"Migrated from [GitLab #"` headers in existing GitHub issues

**API pattern**: GitLab reads go through `glab_api()` / `fetch_all_gitlab()` (handles pagination). GitHub writes go through `gh_api_with_retry()` (handles 403 rate limits with exponential backoff). Rate limiting: 3s between issue/MR creates, 1s between comments, 30s initial backoff on 403.

Each migrated item gets a blockquote header linking back to the original GitLab URL with author and creation date.
