"""对不可信仓库归档进行有界静态扫描；不会解压文件到磁盘。"""
import io
import json
import re
import tarfile
from pathlib import PurePosixPath

MAX_MEMBERS = 5000
MAX_FILES = 1000
MAX_FILE_BYTES = 512 * 1024
MAX_TOTAL_BYTES = 12 * 1024 * 1024
MAX_FINDINGS = 60

DEPENDENCIES = {
    "requirements.txt", "pyproject.toml", "pipfile", "poetry.lock",
    "package.json", "package-lock.json", "yarn.lock", "pnpm-lock.yaml",
    "go.mod", "cargo.toml", "gemfile", "pom.xml", "build.gradle",
    "build.gradle.kts", "composer.json", "environment.yml", "setup.py",
}
ENTRYPOINTS = {
    "dockerfile", "makefile", "manage.py", "main.py", "app.py", "run.py",
    "start.sh", "run.sh", "docker-compose.yml", "compose.yaml", "compose.yml",
}
EXCLUDED_DIRS = {".git", "node_modules", "vendor", "dist", "build", ".venv", "venv", "__pycache__"}
WINDOWS_SUFFIXES = {".bat", ".cmd", ".ps1", ".vbs"}
PATH_RE = re.compile(r"(?<![\w])(?:[A-Za-z]:\\(?:[^\s\"'`<>|]+)|/(?:Users|home|opt|etc|var|tmp|usr/local)/[^\s\"'`<>|]+)")
SECRET_PATTERNS = (
    ("疑似 API 密钥", re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b")),
    ("疑似 AKID 凭证", re.compile(r"\bAKID[A-Za-z0-9]{12,}\b")),
    ("疑似 Bearer 令牌", re.compile(r"\bBearer\s+[A-Za-z0-9_.~+/-]{16,}\b", re.I)),
    ("私钥头部", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA |ENCRYPTED )?PRIVATE KEY-----")),
)


def is_env_file(name):
    base = PurePosixPath(name).name.lower()
    return (base == ".env" or base.startswith(".env.")) and not base.endswith((".example", ".sample", ".template", ".dist"))


def scan_archive(archive, repository, commit, *, omitted_paths=(), pre_partial=False):
    """archive 是 tar.gz 字节；omitted_paths 是只有文件名占位符的未读取文件。"""
    names = set()
    findings = []
    counts = {"path": 0, "secret": 0, "windows": 0, "env": 0}
    scanned = 0
    used_bytes = 0
    skipped = 0
    partial = pre_partial
    omitted_paths = set(omitted_paths)

    def add(kind, severity, title, path, line=None):
        counts[kind] += 1
        if len(findings) < MAX_FINDINGS:
            findings.append({"type": kind, "severity": severity, "title": title,
                             "file": path, "line": line})

    try:
        with tarfile.open(fileobj=io.BytesIO(archive), mode="r|gz") as tar:
            for index, member in enumerate(tar):
                if index >= MAX_MEMBERS:
                    partial = True
                    break
                if member.size > MAX_TOTAL_BYTES:
                    partial = True
                    skipped += 1
                    break  # 不继续解压可能是压缩炸弹的超大成员
                parts = member.name.split("/")
                # GitHub tarballs contain a single prefix folder; discard unsafe paths.
                if len(parts) < 2 or any(p in ("", ".", "..") for p in parts) or "\\" in member.name:
                    continue
                path = "/".join(parts[1:])
                if not member.isfile() or any(p in EXCLUDED_DIRS for p in parts[1:-1]):
                    continue
                names.add(path)
                lower = path.lower()
                if PurePosixPath(lower).suffix in WINDOWS_SUFFIXES:
                    add("windows", "中", "Windows 专用脚本", path)
                if is_env_file(path):
                    add("env", "高", ".env 文件被纳入仓库归档", path)
                if path in omitted_paths or member.size > MAX_FILE_BYTES or scanned >= MAX_FILES or used_bytes + member.size > MAX_TOTAL_BYTES:
                    skipped += 1
                    partial = True
                    continue
                stream = tar.extractfile(member)
                if stream is None:
                    continue
                data = stream.read(MAX_FILE_BYTES + 1)
                if len(data) > MAX_FILE_BYTES:
                    skipped += 1
                    partial = True
                    continue
                if b"\x00" in data[:4096]:
                    skipped += 1
                    continue
                scanned += 1
                used_bytes += len(data)
                for lineno, line in enumerate(data.decode("utf-8", errors="replace").splitlines(), 1):
                    if PATH_RE.search(line):
                        add("path", "中", "疑似硬编码绝对路径", path, lineno)
                    for label, pattern in SECRET_PATTERNS:
                        if pattern.search(line):
                            add("secret", "高", label, path, lineno)
                if lower == "package.json":
                    try:
                        package = json.loads(data)
                        if isinstance(package, dict) and isinstance(package.get("scripts"), dict) and any(
                            key in package["scripts"] for key in ("start", "dev", "serve")
                        ):
                            names.add("__package_start__")
                    except (ValueError, UnicodeDecodeError):
                        pass
    except (tarfile.TarError, OSError, EOFError) as exc:
        raise ValueError("仓库归档损坏或格式不正确") from exc

    if not names:
        raise ValueError("仓库归档未包含可分析文件")
    root = {name.lower() for name in names if "/" not in name}
    has_readme = any(name == "readme" or name.startswith("readme.") for name in root)
    has_dependencies = bool(root & DEPENDENCIES)
    has_startup = bool(root & ENTRYPOINTS) or "__package_start__" in names
    deductions = []

    def deduct(label, amount):
        if amount:
            deductions.append({"reason": label, "points": amount})

    if not has_readme:
        deduct("根目录缺少 README", 20)
    if not has_dependencies:
        deduct("根目录缺少依赖清单", 15)
    if not has_startup:
        deduct("缺少常见启动入口", 15)
    if counts["windows"]:
        deduct("存在 Windows 专用脚本", 8)
    deduct("疑似硬编码路径", min(counts["path"] * 5, 15))
    deduct("疑似敏感信息", min(counts["secret"] * 15, 45))
    if counts["env"]:
        deduct(".env 文件入库", 20)
    score = max(0, 100 - sum(item["points"] for item in deductions))
    return {
        "repository": repository, "commit": commit, "score": score,
        "grade": "就绪" if score >= 80 else "需改进" if score >= 60 else "高风险",
        "checks": {"readme": has_readme, "dependencies": has_dependencies, "startup": has_startup},
        "deductions": deductions, "findings": findings, "finding_counts": counts,
        "stats": {"scanned_files": scanned, "skipped_files": skipped,
                  "reported_findings": len(findings), "partial": partial or len(findings) < sum(counts.values())},
    }
