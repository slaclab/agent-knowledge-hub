"""A revoked or expired GITHUB_TOKEN must not break reads of public repos.

GitHub answers 401 to any request that carries an invalid token, even for a public
resource. The backend falls back to an anonymous request, so a dead token slows
public reads (the anonymous rate limit is 60 requests per hour per IP) instead of
failing them. Only the configured token falls back: a rejected GitHub App token
keeps its error, because an anonymous request cannot read a private repo.
"""
import base64
from unittest.mock import AsyncMock

import httpx
import pytest
import respx

from app.config import settings
from app.services.github import GitHubFetcher, GitHubFetchError, github_scanner
from app.services.github_app import github_app_client
from app.services.scanner import GitHubRef

_SKILL_DIR = "ami/skills/ami-graph-builder"
_SHA = "b" * 40


def _public_ami(rejected_token: str):
    """Stub of api.github.com for the public repo slac-lcls/ami.

    Like GitHub, it answers 401 to the rejected token on every path, and serves
    anonymous requests and any other token.
    """

    def handler(request: httpx.Request) -> httpx.Response:
        if request.headers.get("authorization") == f"Bearer {rejected_token}":
            return httpx.Response(401, json={"message": "Bad credentials"})
        path = request.url.path
        repo = "/repos/slac-lcls/ami"
        if path == repo:
            return httpx.Response(200, json={
                "name": "ami", "default_branch": "master", "visibility": "public",
                "private": False, "pushed_at": "2026-11-01T10:00:00Z",
            })
        if path == f"{repo}/contents/{_SKILL_DIR}":
            return httpx.Response(200, json=[{
                "name": "SKILL.md", "type": "file", "size": 8,
                "path": f"{_SKILL_DIR}/SKILL.md",
            }])
        if path == f"{repo}/contents/{_SKILL_DIR}/SKILL.md":
            return httpx.Response(200, json={
                "type": "file", "content": base64.b64encode(b"# graphs").decode(),
            })
        if path == f"{repo}/readme":
            return httpx.Response(200, text="<h1>ami</h1>")
        if path == f"{repo}/git/ref/heads/master":
            return httpx.Response(200, json={"object": {"sha": _SHA}})
        if path == f"{repo}/tags":
            return httpx.Response(200, json=[])
        return httpx.Response(404)

    return handler


def _authorization_headers(route) -> list:
    return [call.request.headers.get("authorization") for call in route.calls]


_REF = GitHubRef(owner="slac-lcls", repo="ami", branch="master", path=_SKILL_DIR)


@pytest.mark.asyncio
@respx.mock
async def test_fetch_reads_public_repo_when_github_token_is_revoked(monkeypatch):
    monkeypatch.setattr(settings, "github_token", "revoked-pat")
    respx.route(host="api.github.com").mock(side_effect=_public_ami("revoked-pat"))

    snap = await GitHubFetcher().fetch("https://github.com/slac-lcls/ami")

    assert snap.name == "ami"
    # head_sha and the readme come from follow-up calls, which must not reuse the dead token
    assert snap.head_sha == _SHA
    assert snap.readme_html == "<h1>ami</h1>"


@pytest.mark.asyncio
@respx.mock
async def test_fetch_sends_a_working_github_token(monkeypatch):
    monkeypatch.setattr(settings, "github_token", "good-pat")
    route = respx.route(host="api.github.com").mock(side_effect=_public_ami("revoked-pat"))

    snap = await GitHubFetcher().fetch("https://github.com/slac-lcls/ami")

    assert snap.head_sha == _SHA
    assert set(_authorization_headers(route)) == {"Bearer good-pat"}


@pytest.mark.asyncio
@respx.mock
async def test_scan_reads_public_repo_when_github_token_is_revoked(monkeypatch):
    monkeypatch.setattr(settings, "github_token", "revoked-pat")
    respx.route(host="api.github.com").mock(side_effect=_public_ami("revoked-pat"))

    result = await github_scanner.scan(_REF)

    assert result.files["SKILL.md"] == "# graphs"
    assert result.no_skill_files is False


@pytest.mark.asyncio
@respx.mock
async def test_scan_sends_a_working_github_token(monkeypatch):
    monkeypatch.setattr(settings, "github_token", "good-pat")
    route = respx.route(host="api.github.com").mock(side_effect=_public_ami("revoked-pat"))

    result = await github_scanner.scan(_REF)

    assert result.files["SKILL.md"] == "# graphs"
    assert set(_authorization_headers(route)) == {"Bearer good-pat"}


@pytest.mark.asyncio
@respx.mock
async def test_scan_does_not_retry_a_rejected_app_token_anonymously(monkeypatch):
    monkeypatch.setattr(settings, "github_token", None)
    monkeypatch.setattr(settings, "github_private_orgs", "slac-lcls")
    monkeypatch.setattr(github_app_client, "get_token", AsyncMock(return_value="rejected-app-token"))
    monkeypatch.setattr(github_app_client, "invalidate", AsyncMock())
    route = respx.route(host="api.github.com").mock(side_effect=_public_ami("rejected-app-token"))

    with pytest.raises(GitHubFetchError, match="GitHub API error: 401"):
        await github_scanner.scan(_REF)

    assert None not in _authorization_headers(route)
