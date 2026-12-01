from __future__ import annotations

import json
import os
from base64 import b64encode
from dataclasses import dataclass
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import Request, urlopen


class PullRequestError(Exception):
    pass


@dataclass(frozen=True)
class PullRequestRepository:
    provider: str
    owner: str
    repository: str
    web_url: str


@dataclass(frozen=True)
class PullRequestRequest:
    provider: str
    source_owner: str
    source_repository: str
    source_branch: str
    target_owner: str
    target_repository: str
    target_branch: str
    title: str
    description: str
    reviewer: str = ""
    github_token: str = ""
    bitbucket_username: str = ""
    bitbucket_app_password: str = ""


def parse_remote_repository(url: str) -> PullRequestRepository | None:
    url = url.strip()
    if not url:
        return None

    if "://" in url:
        parsed = urlsplit(url)
        host = (parsed.hostname or "").lower()
        path = parsed.path.strip("/")
    else:
        scp_match = url.split(":", 1)
        if len(scp_match) != 2:
            return None
        host = scp_match[0].split("@")[-1].lower()
        path = scp_match[1].strip("/")

    if host == "github.com":
        provider = "github"
        web_host = "github.com"
    elif host in {"bitbucket.org", "ssh.bitbucket.org"}:
        provider = "bitbucket"
        web_host = "bitbucket.org"
    else:
        return None

    path = path.removesuffix(".git").strip("/")
    parts = path.split("/")
    if len(parts) < 2:
        return None
    owner, repository = parts[0], parts[1]
    web_url = f"https://{web_host}/{owner}/{repository}"
    return PullRequestRepository(provider, owner, repository, web_url)


def create_pull_request(request: PullRequestRequest) -> str:
    if request.provider == "github":
        return _create_github_pull_request(request)
    if request.provider == "bitbucket":
        return _create_bitbucket_pull_request(request)
    raise PullRequestError(f"Unsupported pull-request provider: {request.provider}")


def _github_token(request: PullRequestRequest) -> str:
    token = request.github_token.strip() or os.environ.get("GITHUB_TOKEN", "").strip()
    if not token:
        raise PullRequestError(
            "Set GITHUB_TOKEN or enter a GitHub personal access token in the dialog."
        )
    return token


def _create_github_pull_request(request: PullRequestRequest) -> str:
    token = _github_token(request)
    head = request.source_branch
    if (
        request.source_owner.lower() != request.target_owner.lower()
        or request.source_repository.lower() != request.target_repository.lower()
    ):
        head = f"{request.source_owner}:{request.source_branch}"

    payload = {
        "title": request.title,
        "body": request.description,
        "head": head,
        "base": request.target_branch,
    }
    data = _api_json(
        "POST",
        f"https://api.github.com/repos/{quote(request.target_owner, safe='')}/{quote(request.target_repository, safe='')}/pulls",
        payload,
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "RetroFile-Pull-Request",
        },
    )

    reviewer = request.reviewer.strip()
    if reviewer:
        reviewer_login = reviewer
        if "@" in reviewer:
            try:
                search = _api_json(
                    "GET",
                    f"https://api.github.com/search/users?q={quote(reviewer, safe='')}+in:email",
                    None,
                    headers={
                        "Accept": "application/vnd.github+json",
                        "Authorization": f"Bearer {token}",
                        "X-GitHub-Api-Version": "2022-11-28",
                        "User-Agent": "RetroFile-Pull-Request",
                    },
                )
                if search.get("items"):
                    reviewer_login = search["items"][0]["login"]
            except PullRequestError:
                pass
        pull_number = data.get("number")
        if pull_number:
            _api_json(
                "POST",
                f"https://api.github.com/repos/{quote(request.target_owner, safe='')}/{quote(request.target_repository, safe='')}/pulls/{pull_number}/requested_reviewers",
                {"reviewers": [reviewer_login]},
                headers={
                    "Accept": "application/vnd.github+json",
                    "Authorization": f"Bearer {token}",
                    "X-Github-Api-Version": "2022-11-28",
                    "User-Agent": "RetroFile-Pull-Request",
                },
            )
    return str(data.get("html_url") or f"https://github.com/{request.target_owner}/{request.target_repository}/pulls")


def _bitbucket_credentials(request: PullRequestRequest) -> tuple[str, str]:
    username = request.bitbucket_username.strip() or os.environ.get("BITBUCKET_USERNAME", "").strip()
    password = (
        request.bitbucket_app_password.strip()
        or os.environ.get("BITBUCKET_APP_PASSWORD", "").strip()
        or os.environ.get("BITBUCKET_TOKEN", "").strip()
    )
    if not username or not password:
        raise PullRequestError(
            "Set BITBUCKET_USERNAME and BITBUCKET_APP_PASSWORD, or enter them in the dialog."
        )
    return username, password


def _create_bitbucket_pull_request(request: PullRequestRequest) -> str:
    username, password = _bitbucket_credentials(request)
    credentials = b64encode(f"{username}:{password}".encode("utf-8")).decode("ascii")
    headers = {
        "Accept": "application/json",
        "Authorization": f"Basic {credentials}",
        "User-Agent": "RetroFile-Pull-Request",
    }
    payload = {
        "title": request.title,
        "description": request.description,
        "source": {"branch": {"name": request.source_branch}},
        "destination": {"branch": {"name": request.target_branch}},
    }
    if (
        request.source_owner.lower() != request.target_owner.lower()
        or request.source_repository.lower() != request.target_repository.lower()
    ):
        payload["source"]["repository"] = {
            "full_name": f"{request.source_owner}/{request.source_repository}"
        }
    reviewer = request.reviewer.strip()
    if reviewer:
        if reviewer.startswith("{") or reviewer.startswith("~"):
            payload["reviewers"] = [{"uuid": reviewer}]
        else:
            try:
                account = _api_json(
                    "GET",
                    f"https://api.bitbucket.org/2.0/users/{quote(reviewer, safe='')}",
                    None,
                    headers=headers,
                )
                if account.get("uuid"):
                    payload["reviewers"] = [{"uuid": account["uuid"]}]
            except PullRequestError:
                pass

    data = _api_json(
        "POST",
        f"https://api.bitbucket.org/2.0/repositories/{quote(request.target_owner, safe='')}/{quote(request.target_repository, safe='')}/pullrequests",
        payload,
        headers=headers,
    )
    links = data.get("links", {})
    html = links.get("html", {}) if isinstance(links, dict) else {}
    return str(html.get("href") or f"https://bitbucket.org/{request.target_owner}/{request.target_repository}/pull-requests")


def _api_json(method: str, url: str, payload: dict | None, headers: dict[str, str]) -> dict:
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    request = Request(url, data=data, method=method, headers=headers)
    try:
        with urlopen(request, timeout=30) as response:
            body = response.read().decode("utf-8")
            return json.loads(body) if body else {}
    except HTTPError as error:
        detail = error.read().decode("utf-8", errors="replace")
        raise PullRequestError(f"Hosting API HTTP {error.code}: {detail}") from error
    except URLError as error:
        raise PullRequestError(f"Could not reach the hosting API: {error.reason}") from error
