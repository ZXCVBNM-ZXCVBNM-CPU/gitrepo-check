"""启动：python app.py；仅监听本机。"""
import json
import logging
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from github_source import SourceError, fetch_archive, parse_github_url
from git_source import fetch_git_archive, parse_git_url
from scanner import scan_archive

WEB = Path(__file__).parent / "web"


class Handler(BaseHTTPRequestHandler):
    def send_data(self, status, payload, content_type):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        files = {"/": ("index.html", "text/html; charset=utf-8"),
                 "/style.css": ("style.css", "text/css; charset=utf-8"),
                 "/app.js": ("app.js", "text/javascript; charset=utf-8")}
        if self.path not in files:
            return self.send_data(404, b"Not found", "text/plain; charset=utf-8")
        filename, content_type = files[self.path]
        self.send_data(200, (WEB / filename).read_bytes(), content_type)

    def do_POST(self):
        if self.path != "/api/analyze":
            return self.send_json(404, {"error": "接口不存在"})
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 2048:
                return self.send_json(400, {"error": "请求体大小不合法"})
            payload = json.loads(self.rfile.read(length))
            if not isinstance(payload, dict):
                raise ValueError("invalid body")
            url, host = parse_git_url(payload.get("url"))
            if host == "github.com":
                owner, repo = parse_github_url(url)
                archive, commit = fetch_archive(owner, repo)
                report = scan_archive(archive, f"https://github.com/{owner}/{repo}", commit)
            else:
                archive, commit, canonical, omitted, truncated = fetch_git_archive(url)
                report = scan_archive(archive, canonical, commit,
                                      omitted_paths=omitted, pre_partial=truncated)
            return self.send_json(200, report)
        except (ValueError, TypeError) as exc:
            return self.send_json(400, {"error": "请求格式错误"})
        except SourceError as exc:
            return self.send_json(400, {"error": str(exc)})
        except Exception:
            logging.exception("分析失败")
            return self.send_json(502, {"error": "分析失败：归档异常或上游暂不可用"})

    def send_json(self, status, data):
        self.send_data(status, json.dumps(data, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")


if __name__ == "__main__":
    print("打开 http://127.0.0.1:8000")
    ThreadingHTTPServer(("127.0.0.1", 8000), Handler).serve_forever()
