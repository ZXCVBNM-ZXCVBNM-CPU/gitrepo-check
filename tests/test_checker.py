import io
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
