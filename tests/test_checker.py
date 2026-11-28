import io
import ipaddress
import json
import tarfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from unittest.mock import patch

from app import Handler
from github_source import SourceError, fetch_archive, parse_github_url
from git_source import fetch_git_archive, git_command, parse_git_url, public_addresses, safe_env
from scanner import scan_archive

SHA = "a" * 40
REPO = "https://github.com/demo/project"


def make_archive(files):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for name, content in files.items():
            data = content.encode() if isinstance(content, str) else content
            info = tarfile.TarInfo("project-" + SHA + "/" + name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


class CheckerTests(unittest.TestCase):
    def test_clean_project(self):
        archive = make_archive({"README.md": "hello", "requirements.txt": "flask", "main.py": "print('hello')"})
        report = scan_archive(archive, REPO, SHA)
        self.assertEqual(report["score"], 100)
        self.assertEqual(report["commit"], SHA)
        self.assertEqual(report["findings"], [])
        self.assertFalse(report["stats"]["partial"])

    def test_findings_and_no_secret_echo(self):
        secret = "sk-" + "Z" * 24
        archive = make_archive({".env": "TOKEN=" + secret,
                                "deploy.ps1": 'copy C:\\company\\app /Users/alice/app\n',
                                "README.md": "ok", "package.json": '{"scripts":{"start":"node index.js"}}'})
        report = scan_archive(archive, REPO, SHA)
        self.assertTrue(report["checks"]["startup"])
        self.assertEqual(report["score"], 52)  # -8 -10 -15 -20 + 无缺项
        self.assertEqual(report["finding_counts"], {"path": 1, "secret": 1, "windows": 1, "env": 1})
        self.assertNotIn(secret, json.dumps(report))
        self.assertTrue(all("file" in finding for finding in report["findings"]))

    def test_missing_basics_and_env_template(self):
        report = scan_archive(make_archive({".env.example": "KEY=placeholder"}), REPO, SHA)
        self.assertEqual(report["score"], 50)
        self.assertEqual(report["finding_counts"]["env"], 0)

    def test_too_large_file_marks_partial(self):
        report = scan_archive(make_archive({"README.md": "x" * (512 * 1024 + 1)}), REPO, SHA)
        self.assertTrue(report["stats"]["partial"])
        self.assertEqual(report["stats"]["skipped_files"], 1)

    def test_invalid_archive(self):
        with self.assertRaises(ValueError):
            scan_archive(b"not a tar", REPO, SHA)

    def test_traversal_and_symlink_are_not_scanned(self):
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
            for name in ("prefix/../.env", "prefix/README.md"):
                payload = b"sk-" + b"X" * 24 if ".." in name else b"safe"
                info = tarfile.TarInfo(name)
                info.size = len(payload)
                tar.addfile(info, io.BytesIO(payload))
            link = tarfile.TarInfo("prefix/private.key")
            link.type = tarfile.SYMTYPE
            link.linkname = "/etc/passwd"
            tar.addfile(link)
        report = scan_archive(buffer.getvalue(), REPO, SHA)
        self.assertEqual(report["finding_counts"]["secret"], 0)
        self.assertEqual(report["finding_counts"]["env"], 0)
        self.assertEqual(report["stats"]["scanned_files"], 1)

    def test_url_restrictions(self):
        self.assertEqual(parse_github_url(REPO + ".git/"), ("demo", "project"))
        for bad in ("http://github.com/demo/project", "https://github.com.evil.test/a/b",
                    "https://github.com:443/a/b", "https://github.com/a/b/tree/main",
                    "https://github.com/a/b?query=1", "https://user@github.com/a/b",
                    "https://github.com/a/.."):
            with self.subTest(bad=bad), self.assertRaises(SourceError):
                parse_github_url(bad)

    def test_metadata_sha_validated_before_download(self):
        with patch("github_source.fetch", side_effect=[b'{"default_branch":"main"}', b'{"sha":"wrong"}']) as mocked:
            with self.assertRaises(SourceError):
                fetch_archive("demo", "project")
            self.assertEqual(mocked.call_count, 2)

    def test_generic_https_url_and_dns_restrictions(self):
        self.assertEqual(parse_git_url("https://gitlab.com/group/sub/repo.git"),
                         ("https://gitlab.com/group/sub/repo.git", "gitlab.com"))
        for bad in ("http://gitlab.com/a/b", "https://127.0.0.1/a/b",
                    "https://localhost/a/b", "https://gitlab.com:443/a/b",
                    "https://user@gitlab.com/a/b", "https://gitlab.com/a/%2e%2e/b",
                    "https://gitlab.com/a/b?token=x", "https://gitlab.com/a/../b"):
            with self.subTest(bad=bad), self.assertRaises(SourceError):
                parse_git_url(bad)
        with patch("git_source.socket.getaddrinfo", return_value=[
                (None, None, None, None, ("8.8.8.8", 443)),
                (None, None, None, None, ("127.0.0.1", 443))]):
            with self.assertRaises(SourceError):
                public_addresses("evil.org")
        with patch("git_source.socket.getaddrinfo", return_value=[
                (None, None, None, None, ("8.8.8.8", 443))]):
            self.assertEqual(public_addresses("example.org"), [ipaddress.ip_address("8.8.8.8")])
        self.assertNotIn("https_proxy", safe_env())
        self.assertIn("http.followRedirects=false", git_command("example.org", [ipaddress.ip_address("8.8.8.8")]))

    def test_generic_git_snapshot_and_missing_blob(self):
        listing = (b"100644 blob " + b"1" * 40 + b" 5\tREADME.md\x00" +
                   b"100644 blob " + b"2" * 40 + b" 600000\t.env\x00" +
                   b"160000 commit " + b"3" * 40 + b" -\tsubmodule\x00")
        def fake_git(args, **kwargs):
            if "clone" in args:
                return b""
            if "rev-parse" in args:
                return (SHA + "\n").encode()
            if "ls-tree" in args:
                return listing
            if "cat-file" in args:
                return b"hello"
            raise AssertionError(args)
        with patch("git_source.public_addresses", return_value=[ipaddress.ip_address("8.8.8.8")]), \
             patch("git_source.run_git", side_effect=fake_git), \
             patch.dict("git_source.os.environ", {"REPO_GIT_PROXY": ""}):
            archive, commit, canonical, omitted, truncated = fetch_git_archive("https://gitlab.com/a/b.git")
        report = scan_archive(archive, canonical, commit, omitted_paths=omitted, pre_partial=truncated)
        self.assertEqual(omitted, {".env"})
        self.assertTrue(report["checks"]["readme"])
        self.assertEqual(report["finding_counts"]["env"], 1)
        self.assertEqual(report["stats"]["scanned_files"], 1)
        self.assertTrue(report["stats"]["partial"])

    def test_http_api(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            url = f"http://127.0.0.1:{server.server_port}/api/analyze"
            archive = make_archive({"README.md": "ok", "pyproject.toml": "[project]", "run.sh": "echo ok"})
            with patch("app.fetch_archive", return_value=(archive, SHA)):
                request = urllib.request.Request(url, data=json.dumps({"url": REPO}).encode(),
                                                 headers={"Content-Type": "application/json"})
                with urllib.request.urlopen(request, timeout=3) as response:
                    report = json.load(response)
                    self.assertEqual(report["score"], 100)
                    self.assertEqual(response.headers["Cache-Control"], "no-store")
            with patch("app.fetch_git_archive", return_value=(archive, SHA, "https://gitlab.com/a/b", set(), False)):
                request = urllib.request.Request(url, data=b'{"url":"https://gitlab.com/a/b"}')
                with urllib.request.urlopen(request, timeout=3) as response:
                    self.assertEqual(json.load(response)["score"], 100)
            request = urllib.request.Request(url, data=b'{"url":"https://evil.test/a/b"}')
            with self.assertRaises(urllib.error.HTTPError) as error:
                urllib.request.urlopen(request, timeout=3)
            self.assertEqual(error.exception.code, 400)
        finally:
            server.shutdown()
            server.server_close()
            worker.join(timeout=3)


if __name__ == "__main__":
    unittest.main()
