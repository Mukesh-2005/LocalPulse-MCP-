"""Post the report as a GitHub Issue. Inside GitHub Actions the repository and token are provided for free.

One attempt only: a POST must not be retried blindly, or a flaky network could create duplicate issues.
"""
import json
import os
import urllib.error
import urllib.request

from . import net


def post_issue(title, body, repo=None, token=None, api_url=None, labels=("lead-report",)):
    repo = repo or os.environ.get("GITHUB_REPOSITORY")
    token = token or os.environ.get("GITHUB_TOKEN")
    api = (api_url or os.environ.get("GITHUB_API_URL") or "https://api.github.com").rstrip("/")
    if not repo or not token:
        raise net.FetchError("GITHUB_REPOSITORY and GITHUB_TOKEN are not set. Posting works inside GitHub Actions; "
                             "elsewhere use the report file instead.")
    req = urllib.request.Request(
        f"{api}/repos/{repo}/issues", method="POST",
        data=json.dumps({"title": title, "body": body, "labels": list(labels)}).encode("utf-8"),
        headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                 "X-GitHub-Api-Version": "2022-11-28", "Content-Type": "application/json",
                 "User-Agent": net.USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.load(r)["html_url"]
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")[:300]
        raise net.FetchError(f"GitHub refused the issue (HTTP {e.code}). Check the workflow has "
                             f"'issues: write' permission. {detail}")
    except (urllib.error.URLError, TimeoutError) as e:
        raise net.FetchError(f"could not reach GitHub: {e}")
