#!/usr/bin/env python3
"""Migrate GitLab project data to GitHub.

Migrates labels, milestones, issues (with comments), and open MRs (as draft PRs).
Merged/closed MRs are skipped — they're already in git history.

Prerequisites:
  - glab authenticated to your GitLab instance
  - gh authenticated to github.com
  - Open MR branches must already exist on the GitHub remote

Usage:
  # Full migration
  python3 gitlab-to-github-migrate.py \\
    --gitlab-project adari/adarigod \\
    --gitlab-host git.adari.cloud \\
    --github-repo adaricorp/adarigod

  # Dry run
  python3 gitlab-to-github-migrate.py \\
    --gitlab-project adari/adarigod \\
    --gitlab-host git.adari.cloud \\
    --github-repo adaricorp/adarigod \\
    --dry-run

  # Only issues and comments (skip labels, milestones, MRs)
  python3 gitlab-to-github-migrate.py \\
    --gitlab-project adari/adarigod \\
    --gitlab-host git.adari.cloud \\
    --github-repo adaricorp/adarigod \\
    --skip labels milestones mrs
"""

import argparse
import json
import subprocess
import sys
import time
import urllib.parse

PER_PAGE = 100
MAX_RETRIES = 5
BASE_DELAY = 3
RETRY_DELAY = 30


# --- Logging ---

def log(msg: str) -> None:
    ts = time.strftime("%H:%M:%S")
    print(f"[{ts}] {msg}", flush=True)


def warn(msg: str) -> None:
    ts = time.strftime("%H:%M:%S")
    print(f"[{ts}] WARNING: {msg}", file=sys.stderr, flush=True)


# --- GitLab API ---

def glab_api(endpoint: str, hostname: str) -> list | dict:
    result = subprocess.run(
        ["glab", "api", endpoint, "--hostname", hostname],
        capture_output=True, text=True,
    )
    if result.returncode != 0:
        warn(f"glab api failed: {endpoint}\n{result.stderr}")
        return []
    return json.loads(result.stdout)


def fetch_all_gitlab(endpoint: str, hostname: str) -> list[dict]:
    """Fetch all items from a paginated GitLab API endpoint."""
    items: list[dict] = []
    page = 1
    while True:
        sep = "&" if "?" in endpoint else "?"
        data = glab_api(f"{endpoint}{sep}per_page={PER_PAGE}&page={page}", hostname)
        if not isinstance(data, list) or len(data) == 0:
            break
        items.extend(data)
        log(f"  Fetched page {page} ({len(data)} items, {len(items)} total)")
        page += 1
    return items


# --- GitHub API ---

def gh_api_with_retry(endpoint: str, method: str = "GET",
                      json_body: dict | None = None,
                      fields: dict | None = None) -> dict | None:
    """Call GitHub API with exponential backoff on rate limits."""
    for attempt in range(MAX_RETRIES):
        cmd = ["gh", "api", endpoint, "--method", method, "--include"]
        if fields:
            for k, v in fields.items():
                cmd.extend(["-f", f"{k}={v}"])
        if json_body:
            cmd.extend(["--input", "-"])
            result = subprocess.run(
                cmd, capture_output=True, text=True,
                input=json.dumps(json_body),
            )
        else:
            result = subprocess.run(cmd, capture_output=True, text=True)

        parts = result.stdout.split("\n\n", 1)
        headers_str = parts[0] if parts else ""
        body_str = parts[1] if len(parts) > 1 else ""

        if "403" in headers_str:
            retry_after = RETRY_DELAY * (2 ** attempt)
            for line in headers_str.splitlines():
                if line.lower().startswith("retry-after:"):
                    try:
                        retry_after = int(line.split(":", 1)[1].strip()) + 1
                    except ValueError:
                        pass
            log(f"  Rate limited (attempt {attempt + 1}/{MAX_RETRIES}), waiting {retry_after}s...")
            time.sleep(retry_after)
            continue

        if "422" in headers_str:
            warn(f"Validation error: {body_str[:200]}")
            return None

        if result.returncode != 0 and attempt < MAX_RETRIES - 1:
            delay = RETRY_DELAY * (2 ** attempt)
            log(f"  API error (attempt {attempt + 1}/{MAX_RETRIES}), waiting {delay}s...")
            time.sleep(delay)
            continue

        if body_str.strip():
            try:
                return json.loads(body_str)
            except json.JSONDecodeError:
                return {}
        return {}

    warn(f"Failed after {MAX_RETRIES} retries: {endpoint}")
    return None


def gh_create_issue(github_repo: str, title: str, body: str,
                    labels: list[str] | None = None,
                    milestone_number: int | None = None,
                    state: str = "open") -> int | None:
    """Create a GitHub issue. Returns the issue number or None."""
    payload: dict = {"title": title, "body": body}
    if labels:
        payload["labels"] = labels
    if milestone_number:
        payload["milestone"] = milestone_number

    resp = gh_api_with_retry(f"repos/{github_repo}/issues", method="POST", json_body=payload)
    if resp and "number" in resp:
        number = resp["number"]
        if state == "closed":
            gh_api_with_retry(
                f"repos/{github_repo}/issues/{number}",
                method="PATCH",
                fields={"state": "closed", "state_reason": "completed"},
            )
        return number
    return None


# --- Migration steps ---

def migrate_labels(gitlab_project: str, gitlab_host: str, github_repo: str,
                   dry_run: bool) -> None:
    log("Migrating labels...")
    project_encoded = urllib.parse.quote(gitlab_project, safe="")
    labels = glab_api(f"projects/{project_encoded}/labels?per_page={PER_PAGE}", gitlab_host)
    if not isinstance(labels, list):
        warn("Failed to fetch labels")
        return
    for label in labels:
        name = label["name"]
        color = label["color"].lstrip("#")
        desc = label.get("description") or ""
        if dry_run:
            log(f"  [DRY RUN] Would create label: {name} (#{color})")
        else:
            result = subprocess.run(
                ["gh", "label", "create", name, "--repo", github_repo,
                 "--color", color, "--description", desc],
                capture_output=True, text=True,
            )
            if result.returncode == 0:
                log(f"  Created label: {name}")
            else:
                log(f"  Label exists: {name}")


def migrate_milestones(gitlab_project: str, gitlab_host: str, github_repo: str,
                       dry_run: bool) -> dict[str, int]:
    """Migrate milestones. Returns map of title -> GitHub milestone number."""
    log("Migrating milestones...")
    project_encoded = urllib.parse.quote(gitlab_project, safe="")
    milestone_map: dict[str, int] = {}

    milestones = glab_api(
        f"projects/{project_encoded}/milestones?per_page={PER_PAGE}&include_parent_milestones=false",
        gitlab_host,
    )
    if not isinstance(milestones, list):
        warn("Failed to fetch milestones")
        return milestone_map

    for m in milestones:
        title = m["title"]
        desc = m.get("description") or ""
        state = "open" if m["state"] == "active" else "closed"
        due = m.get("due_date") or ""
        if dry_run:
            log(f"  [DRY RUN] Would create milestone: {title} ({state})")
        else:
            payload: dict = {"title": title, "description": desc, "state": state}
            if due:
                payload["due_on"] = f"{due}T00:00:00Z"
            resp = gh_api_with_retry(
                f"repos/{github_repo}/milestones", method="POST", json_body=payload,
            )
            if resp and "number" in resp:
                milestone_map[title] = resp["number"]
                log(f"  Created milestone: {title} (#{resp['number']})")
            else:
                # Maybe it already exists
                existing = gh_api_with_retry(
                    f"repos/{github_repo}/milestones?state=all&per_page=100",
                )
                if isinstance(existing, list):
                    for em in existing:
                        if em["title"] == title:
                            milestone_map[title] = em["number"]
                            break
                log(f"  Milestone exists or failed: {title}")

    return milestone_map


def migrate_issues(gitlab_project: str, gitlab_host: str, github_repo: str,
                   milestone_map: dict[str, int], dry_run: bool) -> dict[int, int]:
    """Migrate issues. Returns map of GitLab iid -> GitHub issue number."""
    log("Fetching all GitLab issues...")
    project_encoded = urllib.parse.quote(gitlab_project, safe="")
    issues = fetch_all_gitlab(
        f"projects/{project_encoded}/issues?sort=asc&order_by=created_at",
        gitlab_host,
    )
    issues.sort(key=lambda x: x["iid"])
    total = len(issues)
    log(f"Total issues to migrate: {total}")

    iid_map: dict[int, int] = {}
    count = 0

    for issue in issues:
        iid = issue["iid"]
        title = issue["title"]
        state = "open" if issue["state"] == "opened" else "closed"
        author = issue["author"]["username"]
        created = issue["created_at"]
        labels = issue.get("labels") or []
        milestone_obj = issue.get("milestone")
        milestone_title = milestone_obj["title"] if milestone_obj else None
        milestone_number = milestone_map.get(milestone_title) if milestone_title else None
        web_url = issue["web_url"]
        desc = issue.get("description") or ""

        header = f"> Migrated from [GitLab #{iid}]({web_url}) | Author: @{author} | Created: {created}\n\n"
        body = header + desc

        count += 1
        if dry_run:
            log(f"  [DRY RUN] [{count}/{total}] Issue #{iid}: {title} ({state})")
        else:
            gh_num = gh_create_issue(
                github_repo, title=title, body=body,
                labels=labels or None,
                milestone_number=milestone_number, state=state,
            )
            if gh_num:
                iid_map[iid] = gh_num
                log(f"  [{count}/{total}] GitLab #{iid} -> GitHub #{gh_num}: {title} ({state})")
            else:
                warn(f"  [{count}/{total}] Failed to create issue #{iid}: {title}")
            time.sleep(BASE_DELAY)

    log(f"Issues migration complete: {count} issues")
    return iid_map


def migrate_open_mrs(gitlab_project: str, gitlab_host: str, github_repo: str,
                     dry_run: bool) -> None:
    """Migrate open MRs as draft PRs. Branches must already exist on GitHub."""
    log("Fetching open GitLab merge requests...")
    project_encoded = urllib.parse.quote(gitlab_project, safe="")
    mrs = fetch_all_gitlab(
        f"projects/{project_encoded}/merge_requests?state=opened&sort=asc&order_by=created_at",
        gitlab_host,
    )
    mrs.sort(key=lambda x: x["iid"])
    total = len(mrs)
    log(f"Open merge requests: {total}")

    if total == 0:
        log("  No open MRs to migrate")
        return

    for i, mr in enumerate(mrs, 1):
        iid = mr["iid"]
        title = mr["title"]
        author = mr["author"]["username"]
        created = mr["created_at"]
        source = mr.get("source_branch", "")
        target = mr.get("target_branch", "")
        labels = mr.get("labels") or []
        web_url = mr["web_url"]
        desc = mr.get("description") or ""

        header = f"> Migrated from [GitLab !{iid}]({web_url}) | Author: @{author} | Created: {created}\n\n"
        body = header + desc

        if dry_run:
            log(f"  [DRY RUN] [{i}/{total}] MR !{iid}: {title} ({source} -> {target})")
        else:
            cmd = [
                "gh", "pr", "create", "--repo", github_repo,
                "--head", source, "--base", target,
                "--title", title, "--body", body, "--draft",
            ]
            if labels:
                cmd.extend(["--label", ",".join(labels)])

            result = subprocess.run(cmd, capture_output=True, text=True)
            if result.returncode == 0:
                pr_url = result.stdout.strip()
                log(f"  [{i}/{total}] GitLab !{iid} -> {pr_url}: {title}")
            else:
                warn(f"  [{i}/{total}] Failed to create PR for !{iid}: {result.stderr.strip()}")
            time.sleep(BASE_DELAY)

    log(f"Open MRs migration complete: {total} PRs")


def migrate_comments(gitlab_project: str, gitlab_host: str, github_repo: str,
                     iid_map: dict[int, int], dry_run: bool) -> None:
    """Migrate issue comments. Uses iid_map to find GitHub issue numbers."""
    log("Fetching all GitLab issues for comment migration...")
    project_encoded = urllib.parse.quote(gitlab_project, safe="")

    # If no iid_map provided (e.g. comments-only rerun), build it from GitHub
    if not iid_map:
        log("  Building issue mapping from existing GitHub issues...")
        page = 1
        while True:
            result = subprocess.run(
                ["gh", "api",
                 f"repos/{github_repo}/issues?state=all&per_page=100&page={page}&sort=created&direction=asc"],
                capture_output=True, text=True,
            )
            if result.returncode != 0:
                break
            batch = json.loads(result.stdout)
            if not batch:
                break
            for issue in batch:
                body = issue.get("body") or ""
                if "Migrated from [GitLab #" in body:
                    try:
                        start = body.index("Migrated from [GitLab #") + len("Migrated from [GitLab #")
                        end = body.index("]", start)
                        iid_map[int(body[start:end])] = issue["number"]
                    except (ValueError, IndexError):
                        pass
            page += 1
        log(f"  Found {len(iid_map)} mapped issues")

    issues = fetch_all_gitlab(
        f"projects/{project_encoded}/issues?sort=asc&order_by=created_at",
        gitlab_host,
    )
    issues.sort(key=lambda x: x["iid"])
    issues_with_comments = [i for i in issues if i.get("user_notes_count", 0) > 0]
    log(f"Issues with comments: {len(issues_with_comments)}")

    for issue in issues_with_comments:
        iid = issue["iid"]
        gh_number = iid_map.get(iid)
        if not gh_number:
            continue

        notes = glab_api(
            f"projects/{project_encoded}/issues/{iid}/notes?per_page=100&sort=asc",
            gitlab_host,
        )
        if not isinstance(notes, list):
            continue

        comment_count = 0
        for note in notes:
            if note.get("system", False):
                continue
            author = note["author"]["username"]
            created = note["created_at"]
            body = note.get("body") or ""
            header = f"> Comment by @{author} on {created}\n\n"
            full_body = header + body

            if dry_run:
                comment_count += 1
            else:
                resp = gh_api_with_retry(
                    f"repos/{github_repo}/issues/{gh_number}/comments",
                    method="POST",
                    json_body={"body": full_body},
                )
                if resp is not None:
                    comment_count += 1
                else:
                    warn(f"Failed to add comment to GitHub #{gh_number}")
                time.sleep(1)

        if dry_run and comment_count:
            log(f"  [DRY RUN] Issue #{iid}: {comment_count} comments")
        elif comment_count > 0:
            log(f"  Issue #{iid} -> GitHub #{gh_number}: {comment_count} comments")

    log("Issue comments migration complete")


# --- Main ---

def main() -> None:
    parser = argparse.ArgumentParser(
        description="Migrate GitLab project data to GitHub",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--gitlab-project", required=True,
                        help="GitLab project path (e.g. adari/adarigod)")
    parser.add_argument("--gitlab-host", required=True,
                        help="GitLab hostname (e.g. git.adari.cloud)")
    parser.add_argument("--github-repo", required=True,
                        help="GitHub owner/repo (e.g. adaricorp/adarigod)")
    parser.add_argument("--dry-run", action="store_true",
                        help="Preview without making changes")
    parser.add_argument("--skip", nargs="+", default=[],
                        choices=["labels", "milestones", "issues", "mrs", "comments"],
                        help="Skip specific migration steps")
    args = parser.parse_args()

    gitlab_url = f"https://{args.gitlab_host}"
    log("=== GitLab -> GitHub Migration ===")
    log(f"Source: {gitlab_url}/{args.gitlab_project}")
    log(f"Target: https://github.com/{args.github_repo}")
    log(f"Rate limit: {BASE_DELAY}s between creates, {RETRY_DELAY}s initial backoff on 403")
    if args.skip:
        log(f"Skipping: {', '.join(args.skip)}")
    if args.dry_run:
        log("*** DRY RUN MODE ***")
    print()

    milestone_map: dict[str, int] = {}
    iid_map: dict[int, int] = {}

    if "labels" not in args.skip:
        migrate_labels(args.gitlab_project, args.gitlab_host, args.github_repo, args.dry_run)
        print()

    if "milestones" not in args.skip:
        milestone_map = migrate_milestones(
            args.gitlab_project, args.gitlab_host, args.github_repo, args.dry_run,
        )
        print()

    if "issues" not in args.skip:
        iid_map = migrate_issues(
            args.gitlab_project, args.gitlab_host, args.github_repo,
            milestone_map, args.dry_run,
        )
        print()

    if "mrs" not in args.skip:
        migrate_open_mrs(args.gitlab_project, args.gitlab_host, args.github_repo, args.dry_run)
        print()

    if "comments" not in args.skip:
        migrate_comments(
            args.gitlab_project, args.gitlab_host, args.github_repo,
            iid_map, args.dry_run,
        )
        print()

    log("=== Migration complete ===")


if __name__ == "__main__":
    main()
