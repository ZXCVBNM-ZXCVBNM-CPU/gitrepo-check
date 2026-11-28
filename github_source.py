"""仅向固定 GitHub API 和 codeload 域名发起请求。"""
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request

MAX_DOWNLOAD_BYTES = 20 * 1024 * 1024
NAME_RE = re.compile(r"[A-Za-z0-9_.-]{1,100}\Z")
SHA_RE = re.compile(r"[0-9a-f]{40}\Z")


class SourceError(Exception):
    pass


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise SourceError("上游发生重定向，已拒绝跨站访问")


OPENER = urllib.request.build_opener(NoRedirect)


def parse_github_url(url):
    if not isinstance(url, str) or len(url) > 300:
        raise SourceError("请输入有效的 GitHub 仓库链接")
    parsed = urllib.parse.urlsplit(url)
    if (parsed.scheme != "https" or parsed.netloc != "github.com" or
            parsed.query or parsed.fragment or parsed.username or parsed.password):
        raise SourceError("仅支持 https://github.com/用户名/仓库名")
    parts = parsed.path.strip("/").split("/")
    if len(parts) != 2:
        raise SourceError("请填写仓库首页链接，不要填写文件或分支链接")
    owner, repo = parts
    if repo.endswith(".git"):
        repo = repo[:-4]
    if not all(NAME_RE.fullmatch(part) and part not in (".", "..") for part in (owner, repo)):
        raise SourceError("仓库用户名或名称无效")
    return owner, repo


def fetch(url, *, accept_json=False):
    headers = {"User-Agent": "repo-readiness-checker/1.0", "Accept": "application/vnd.github+json" if accept_json else "application/octet-stream"}
    token = os.environ.get("GITHUB_TOKEN")
    if token and accept_json:
        headers["Authorization"] = "Bearer " + token
    request = urllib.request.Request(url, headers=headers)
    try:
        with OPENER.open(request, timeout=15) as response:
            length = response.headers.get("Content-Length")
            if length and int(length) > MAX_DOWNLOAD_BYTES:
                raise SourceError("仓库归档超过 20 MiB 下载限制")
            data = response.read(MAX_DOWNLOAD_BYTES + 1)
            if len(data) > MAX_DOWNLOAD_BYTES:
                raise SourceError("仓库归档超过 20 MiB 下载限制")
            return data
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise SourceError("仓库不存在或不是公开仓库") from exc
        if exc.code in (403, 429):
            raise SourceError("GitHub 限流或拒绝访问，请稍后重试；可配置 GITHUB_TOKEN") from exc
        raise SourceError(f"GitHub 请求失败（HTTP {exc.code}）") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise SourceError("连接 GitHub 失败，请稍后重试") from exc


def fetch_archive(owner, repo):
    base = f"https://api.github.com/repos/{owner}/{repo}"
    try:
        metadata = json.loads(fetch(base, accept_json=True))
        branch = metadata["default_branch"]
        if not isinstance(branch, str) or not branch:
            raise ValueError("invalid branch")
        encoded_branch = urllib.parse.quote(branch, safe="")
        commit = json.loads(fetch(f"{base}/commits/{encoded_branch}", accept_json=True))["sha"]
        if not isinstance(commit, str) or not SHA_RE.fullmatch(commit):
            raise ValueError("invalid SHA")
    except (ValueError, KeyError, TypeError) as exc:
        raise SourceError("GitHub 返回的仓库元数据无效") from exc
    archive = fetch(f"https://codeload.github.com/{owner}/{repo}/tar.gz/{commit}")
    return archive, commit
