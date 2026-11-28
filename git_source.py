"""通用公开 HTTPS Git 源：受限浅克隆，不检出工作树或运行仓库脚本。"""
import ipaddress
import io
import os
import re
import resource
import signal
import socket
import subprocess
import tarfile
import tempfile
import time
import urllib.parse

from github_source import SourceError
from scanner import EXCLUDED_DIRS, MAX_FILE_BYTES, MAX_FILES, MAX_MEMBERS, MAX_TOTAL_BYTES

HOST_RE = re.compile(r"(?=.{1,253}\Z)[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+\Z")
PART_RE = re.compile(r"[A-Za-z0-9_.-]{1,100}\Z")
OID_RE = re.compile(rb"[0-9a-f]{40,64}\Z")
MAX_TREE_BYTES = 2 * 1024 * 1024
MAX_PACK_BYTES = 40 * 1024 * 1024


def parse_git_url(url):
    if not isinstance(url, str) or len(url) > 500 or any(ord(ch) < 33 or ord(ch) > 126 for ch in url):
        raise SourceError("请输入有效的公开 HTTPS Git 仓库地址")
    try:
        parsed = urllib.parse.urlsplit(url)
        hostname = parsed.hostname
        port = parsed.port
    except ValueError as exc:
        raise SourceError("仓库地址格式不正确") from exc
    if (parsed.scheme != "https" or not hostname or parsed.username or parsed.password or
            port is not None or parsed.query or parsed.fragment or parsed.netloc != hostname or
            not HOST_RE.fullmatch(hostname) or hostname.lower() != hostname or
            hostname.endswith((".local", ".internal", ".localhost", ".test", ".example"))):
        raise SourceError("仅支持无凭证、无端口的公网域名 HTTPS Git 地址")
    try:
        ipaddress.ip_address(hostname)
    except ValueError:
        pass
    else:
        raise SourceError("不接受 IP 地址，请使用公网域名")
    parts = parsed.path.strip("/").split("/")
    if (len(parts) < 2 or len(parts) > 10 or any(
            not PART_RE.fullmatch(p) or p in (".", "..") for p in parts)):
        raise SourceError("仓库路径无效，请使用仓库首页或 HTTPS 克隆地址")
    return url.rstrip("/"), hostname


def public_addresses(hostname):
    try:
        addresses = {ipaddress.ip_address(record[4][0]) for record in socket.getaddrinfo(
            hostname, 443, type=socket.SOCK_STREAM)}
    except (socket.gaierror, ValueError, OSError) as exc:
        raise SourceError("无法解析仓库域名") from exc
    if not addresses or any(not ip.is_global for ip in addresses):
        raise SourceError("仓库域名指向非公网地址，已拒绝访问")
    return sorted(addresses, key=str)


def limit_process():
    resource.setrlimit(resource.RLIMIT_FSIZE, (MAX_PACK_BYTES, MAX_PACK_BYTES))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))


def run_git(args, *, folder, env, deadline, limit=MAX_TREE_BYTES):
    """命令超时杀掉整个进程组；限制 stdout，避免 git 输出耗尽内存。"""
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise SourceError("Git 仓库处理超时")
    try:
        proc = subprocess.Popen(args, cwd=folder, env=env, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, start_new_session=True, preexec_fn=limit_process)
    except OSError as exc:
        raise SourceError("Git 命令不可用或执行失败") from exc
    try:
        # read(limit+1) 可能等待输出结束；进程组由服务端计时器负责中断。
        import threading
        def stop_group():
            if proc.poll() is None:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
        timer = threading.Timer(min(remaining, 50), stop_group)
        timer.start()
        try:
            output = proc.stdout.read(limit + 1)
            if len(output) > limit:
                raise SourceError("Git 仓库输出超过扫描限制")
            if proc.wait() != 0:
                raise SourceError("无法读取公开 Git 仓库（仓库不存在、需要认证或超出资源限制）")
            return output
        finally:
            timer.cancel()
    except (OSError, subprocess.SubprocessError) as exc:
        raise SourceError("Git 命令不可用或执行失败") from exc
    finally:
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
        proc.stdout.close()


def git_command(host, addresses, proxy=None):
    # 必须清空用户/系统 git 配置，否则 insteadOf、proxy 等可改写实际目标。
    options = ["git", "-c", "protocol.allow=never", "-c", "protocol.https.allow=always",
               "-c", "http.followRedirects=false", "-c", "http.lowSpeedLimit=1000",
               "-c", "http.lowSpeedTime=10", "-c", "http.proxy=" + (proxy or "")]
    for ip in addresses:
        ip_text = f"[{ip}]" if ip.version == 6 else str(ip)
        options += ["-c", f"http.curloptResolve=+{host}:443:{ip_text}"]
    return options


def safe_env():
    env = {"PATH": os.defpath, "HOME": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_TERMINAL_PROMPT": "0",
           "GIT_ASKPASS": "/bin/false", "GIT_LFS_SKIP_SMUDGE": "1",
           "GIT_NO_REPLACE_OBJECTS": "1", "GIT_CONFIG_COUNT": "0",
           "GIT_PROTOCOL_FROM_USER": "0"}
    # 不继承用户的代理配置。仅管理员显式设置可信出口代理时启用。
    proxy = os.environ.get("REPO_GIT_PROXY")
    if proxy:
        parsed = urllib.parse.urlsplit(proxy)
        if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.password:
            raise SourceError("REPO_GIT_PROXY 配置无效")
    return env


def fetch_git_archive(url):
    canonical, host = parse_git_url(url)
    addresses = public_addresses(host)
    env = safe_env()
    base = git_command(host, addresses, os.environ.get("REPO_GIT_PROXY"))
    deadline = time.monotonic() + 85
    with tempfile.TemporaryDirectory(prefix="repo-check-") as folder:
        repo = os.path.join(folder, "source")
        run_git(base + ["clone", "--quiet", "--depth", "1",
                        "--no-checkout", "--single-branch", "--", canonical, repo],
                folder=folder, env=env, deadline=deadline, limit=1024)
        local = base + ["-C", repo]
        commit = run_git(local + ["rev-parse", "HEAD"], folder=folder, env=env, deadline=deadline).decode().strip()
        if not re.fullmatch(r"[0-9a-f]{40,64}", commit):
            raise SourceError("无法验证 Git commit")
        listing = run_git(local + ["ls-tree", "-rlz", "--full-tree", "HEAD"],
                          folder=folder, env=env, deadline=deadline, limit=MAX_TREE_BYTES)
        archive = io.BytesIO()
        omitted = set()
        truncated = False
        used_bytes = 0
        with tarfile.open(fileobj=archive, mode="w:gz") as tar:
            for index, entry in enumerate(listing.split(b"\x00")):
                if not entry:
                    continue
                if index >= MAX_MEMBERS:
                    truncated = True
                    break
                try:
                    metadata, path_bytes = entry.split(b"\t", 1)
                    mode, kind, oid, size_text = metadata.split()
                    path = path_bytes.decode("utf-8")
                    if kind != b"blob" or mode == b"120000":
                        continue  # 跳过符号链接、子模块等；子模块无文件大小
                    size = int(size_text)
                except (ValueError, UnicodeDecodeError) as exc:
                    raise SourceError("Git 文件列表格式错误") from exc
                if not OID_RE.fullmatch(oid):
                    raise SourceError("Git 对象编号格式错误")
                if (path.startswith("/") or "\\" in path or any(
                        component in ("", ".", "..") for component in path.split("/")) or
                        any(component in EXCLUDED_DIRS for component in path.split("/")[:-1])):
                    continue
                # 超限文件保留名称为零字节占位符，仍可识别 README/.env/Windows 扩展名。
                if size > MAX_FILE_BYTES or size < 0 or index >= MAX_FILES or used_bytes + size > MAX_TOTAL_BYTES:
                    data = b""
                    omitted.add(path)
                else:
                    data = run_git(local + ["cat-file", "blob", oid.decode()], folder=folder,
                                   env=env, deadline=deadline, limit=MAX_FILE_BYTES)
                    if len(data) != size:
                        raise SourceError("Git 对象大小与文件列表不一致")
                    used_bytes += size
                info = tarfile.TarInfo("snapshot/" + path)
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
        return archive.getvalue(), commit, canonical, omitted, truncated
