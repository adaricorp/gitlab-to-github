# gitlab-to-github

Migrate GitLab project data to GitHub — issues, labels, milestones, comments, and open merge requests (as draft PRs).

Merged and closed MRs are **not** migrated. They're already in your git history. This tool focuses on the metadata that `git push --mirror` doesn't carry over.

## What gets migrated

| GitLab | GitHub | Notes |
|---|---|---|
| Labels | Labels | Name, color, description |
| Milestones | Milestones | Title, description, state, due date |
| Issues (open + closed) | Issues | Title, description, labels, milestone, state |
| Issue comments | Issue comments | Non-system comments with author attribution |
| Open MRs | Draft PRs | Branches must already exist on GitHub |

Each migrated item includes a header linking back to the original GitLab URL with the original author and creation date.

## Prerequisites

- **Python 3.12+**
- [**glab**](https://gitlab.com/gitlab-org/cli) — GitLab CLI, authenticated to your instance
- [**gh**](https://cli.github.com/) — GitHub CLI, authenticated to github.com

```bash
# macOS
brew install glab gh

# Authenticate
glab auth login --hostname gitlab.example.com
gh auth login
```

## Usage

### 1. Push your repo to GitHub

```bash
# Create the GitHub repo first (via gh or the web UI)
gh repo create myorg/myrepo --private

# Mirror push (copies all branches, tags, and history)
git push github --mirror
```

### 2. Clean up branches (optional)

The mirror push copies all branches, including stale ones. Delete everything except what you need:

```bash
# Delete all remote branches except master and any you want to keep
git branch -r --list 'github/*' \
  | sed 's|github/||' \
  | grep -v -E '^(master|main|my-feature)$' \
  | sed 's|^|:refs/heads/|' \
  | xargs git push github
```

### 3. Push open MR branches to GitHub

The migration creates draft PRs for open MRs, but the source branches must exist on GitHub first:

```bash
# Example: push a branch from your GitLab remote to GitHub
git push github origin/my-feature:refs/heads/my-feature
```

### 4. Run the migration

```bash
# Dry run first (no changes made)
python3 migrate.py \
  --gitlab-project mygroup/myrepo \
  --gitlab-host gitlab.example.com \
  --github-repo myorg/myrepo \
  --dry-run

# Run for real
python3 migrate.py \
  --gitlab-project mygroup/myrepo \
  --gitlab-host gitlab.example.com \
  --github-repo myorg/myrepo
```

### Selective migration

Skip steps you don't need:

```bash
# Only migrate issues and comments
python3 migrate.py \
  --gitlab-project mygroup/myrepo \
  --gitlab-host gitlab.example.com \
  --github-repo myorg/myrepo \
  --skip labels milestones mrs

# Only migrate open MRs as draft PRs
python3 migrate.py \
  --gitlab-project mygroup/myrepo \
  --gitlab-host gitlab.example.com \
  --github-repo myorg/myrepo \
  --skip labels milestones issues comments
```

Available skip values: `labels`, `milestones`, `issues`, `mrs`, `comments`

### Re-running comments separately

If the migration is interrupted (e.g., auth token expires), you can re-run just the comments step. The script will automatically rebuild the GitLab-to-GitHub issue number mapping from existing migrated issues:

```bash
python3 migrate.py \
  --gitlab-project mygroup/myrepo \
  --gitlab-host gitlab.example.com \
  --github-repo myorg/myrepo \
  --skip labels milestones issues mrs
```

## Rate limiting

The script includes automatic retry with exponential backoff for GitHub API rate limits:

- **3 seconds** between issue/MR creates
- **1 second** between comment creates
- **30 seconds** initial backoff on 403 (doubles on each retry, up to 5 retries)

For a project with ~500 issues and ~100 comments, expect the migration to take **30-40 minutes**.

## Limitations

- **Issue numbers won't match.** GitHub assigns numbers sequentially. Each migrated issue includes a link back to the original GitLab issue.
- **All items appear as created by the token owner.** GitHub doesn't support creating items on behalf of other users. A header with the original author is added to each item.
- **Attachments are not migrated.** Images and files linked in issue descriptions remain on GitLab. If you plan to decommission GitLab, download attachments first.
- **Merged/closed MRs are skipped.** The commit history is already in your repo. Use `git log --merges` to browse merge history.
- **MR comments are not migrated.** Only issue comments are migrated.
- **GitLab-specific markdown** (e.g., `/label`, `/assign`, quick actions) is migrated as-is and won't render on GitHub.

## Dual-remote setup

To push to both GitHub and GitLab during a transition period:

```bash
# Set origin to fetch from GitHub, push to both
git remote set-url origin git@github.com:myorg/myrepo.git
git remote set-url --add --push origin git@github.com:myorg/myrepo.git
git remote set-url --add --push origin git@gitlab.example.com:mygroup/myrepo.git

# Verify
git remote -v
# origin  git@github.com:myorg/myrepo.git (fetch)
# origin  git@github.com:myorg/myrepo.git (push)
# origin  git@gitlab.example.com:mygroup/myrepo.git (push)

# Now `git push` pushes to both, `git pull` fetches from GitHub

# When ready to drop GitLab:
git remote set-url --delete --push origin git@gitlab.example.com:mygroup/myrepo.git
```

## License

MIT
