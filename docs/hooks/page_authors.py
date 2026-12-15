"""mkdocs hook: 取每页的作者（首次提交者）和最后修改人（最后提交者）。

通过 git log 取首尾提交的作者和日期。GitHub API 可用时补充用户名、头像和主页。
可选的环境变量 MKDOCS_GIT_COMMITTERS_APIKEY 用于提高 API 请求额度。
"""
import logging
import os
import subprocess
from functools import cache

import requests

REPO = "xuchi-0808/Ascend-Inference-wiki"

_log = logging.getLogger("mkdocs.hooks.page_authors")
_session = requests.Session()
_token = os.environ.get("MKDOCS_GIT_COMMITTERS_APIKEY", "")
if _token:
    _session.headers["Authorization"] = f"token {_token}"

_github_available = True


def on_pre_build(**kwargs):
    global _github_available
    _github_available = True
    _github_author.cache_clear()


@cache
def _github_author(sha):
    global _github_available
    if not _github_available:
        return {}
    try:
        response = _session.get(
            f"https://api.github.com/repos/{REPO}/commits/{sha}", timeout=10
        )
        response.raise_for_status()
        data = response.json()
    except (requests.RequestException, ValueError) as error:
        response = getattr(error, "response", None)
        status = response.status_code if response is not None else None
        if status in (401, 403, 429) or isinstance(
            error, (requests.ConnectionError, requests.Timeout)
        ):
            _github_available = False
        _log.info(
            "GitHub author lookup failed for %s (%s), using Git",
            sha[:7], status or type(error).__name__,
        )
        return {}
    author = data.get("author") if isinstance(data, dict) else None
    return author if isinstance(author, dict) else {}


def _commit_author(sha, git_name):
    author = _github_author(sha)
    name = author.get("login") or git_name
    if not name:
        return None
    return {
        "name": name,
        "url": author.get("html_url") or "",
        "avatar": author.get("avatar_url") or "",
    }


def on_page_context(context, page, config, **kwargs):
    src = page.file.abs_src_path
    if not src:
        return context
    repo_root = os.path.dirname(config["docs_dir"])
    rel = os.path.relpath(src, repo_root)
    if rel.startswith(os.pardir + os.sep):
        return context
    try:
        history = subprocess.check_output(
            ["git", "log", "--follow", "--format=%H %as %an", "--", rel],
            cwd=repo_root,
            stderr=subprocess.DEVNULL,
            encoding="utf-8",
            errors="replace",
        ).splitlines()
    except (OSError, subprocess.CalledProcessError) as error:
        _log.info("Cannot read Git history for %s (%s)", rel, error)
        return context
    if not history:
        return context

    first_sha, _, first_name = history[-1].split(" ", 2)
    last_sha, last_date, last_name = history[0].split(" ", 2)
    context["page_first_author"] = _commit_author(first_sha, first_name)
    context["page_last_author"] = _commit_author(last_sha, last_name)
    context["last_commit_date"] = last_date
    return context
