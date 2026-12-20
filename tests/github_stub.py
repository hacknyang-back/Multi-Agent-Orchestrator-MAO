"""루프백 GitHub 대역. 어댑터가 쓰는 REST 경로만 흉내 낸다. 외부 호출은 없다."""
import http.server
import io
import json
import re
import threading
import zipfile

from hacknyang.remote import workflow_blob

HEAD = "c" * 40


class GitHubStub:
    def __init__(self):
        self.requests, self.runs, self.dispatches = [], {}, []
        self.blob, self.known_commits, self.lose_reply, self.reject = workflow_blob(), None, False, None
        self.refuse_cancel = self.finish_at_once = False
        self.down = 0  # 이만큼의 상태 조회를 503으로 답한다
        self.build = lambda c, rid: {}
        stub = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def reply(self, code, body=b"", **headers):
                body = body if isinstance(body, bytes) else json.dumps(body).encode()
                self.send_response(code)
                for k, v in {"Content-Length": str(len(body)), **headers}.items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                path, _, query = self.path.partition("?")
                stub.requests.append(("GET", self.path, dict(self.headers), None))
                if path.startswith("/blob/"):
                    return self.reply(200, stub.zip(path.removeprefix("/blob/")))
                if m := re.fullmatch(r"/repos/[^/]+/[^/]+/commits/(\w+)", path):
                    known = m[1] if re.fullmatch("[0-9a-f]{40}", m[1]) else HEAD
                    return self.reply(404, {}) if stub.known_commits is not None and m[1] not in stub.known_commits else self.reply(200, {"sha": known})
                if "/contents/" in path:
                    return self.reply(200, {"sha": stub.blob})
                if path.endswith("/runs"):
                    return self.reply(200, {"workflow_runs": list(stub.runs.values())})
                if m := re.fullmatch(r".*/runs/(\d+)/artifacts", path):
                    r = stub.runs[m[1]]
                    return self.reply(200, {"artifacts": [{"id": int(m[1]), "name": f"hn-result-{r['display_title'].split()[1]}", "expired": False}]})
                if m := re.fullmatch(r".*/runs/(\d+)", path):
                    if stub.down:
                        stub.down -= 1
                        return self.reply(503, {})
                    return self.reply(200, stub.runs[m[1]]) if m[1] in stub.runs else self.reply(404, {})
                if m := re.fullmatch(r".*/artifacts/(\d+)/zip", path):
                    return self.reply(302, Location=f"{stub.url}/blob/{m[1]}")
                self.reply(404, {})

            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                stub.requests.append(("POST", self.path, dict(self.headers), json.loads(body) if body else None))
                if m := re.fullmatch(r".*/runs/(\d+)/cancel", self.path):
                    if stub.refuse_cancel:
                        return self.reply(403, {})
                    stub.runs[m[1]].update(status="completed", conclusion="cancelled")
                    return self.reply(202, {})
                if stub.reject:
                    return self.reply(stub.reject, {})
                d = json.loads(body)
                stub.dispatches.append(d)
                rid = str(9000 + len(stub.dispatches))
                repo = re.match(r"/repos/([^/]+/[^/]+)/", self.path)[1]
                stub.runs[rid] = {"id": int(rid), "run_attempt": 1, "status": "in_progress", "conclusion": None, "display_title": f"hn {d['inputs']['request_id']}",
                                  "head_sha": HEAD, "path": ".github/workflows/hn-build.yml@refs/heads/main", "event": "workflow_dispatch", "repository": {"full_name": repo}}
                if stub.finish_at_once:
                    stub.finish(rid)
                if stub.lose_reply:  # 실행은 생겼지만 답을 주지 않고 끊는다
                    self.close_connection = True
                    return self.connection.close()
                self.reply(200, {"workflow_run_id": int(rid)})

        self.http = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.http.server_port}"
        threading.Thread(target=self.http.serve_forever, daemon=True).start()

    def finish(self, rid, conclusion="success"):
        self.runs[rid].update(status="completed", conclusion=conclusion)

    def zip(self, rid):
        import hashlib
        d, r = self.dispatches[int(rid) - 9001]["inputs"], self.runs[rid]
        files = {"SlugTool.dll": b"dll", "SlugTool.exe": b"exe"}
        doc = {"schema": 1, "request_id": d["request_id"], "repository": r["repository"]["full_name"], "commit": d["commit"], "profile": d["profile"],
               "run_id": int(rid), "run_attempt": 1, "runner": {"os": "대역 Windows", "image": "stub", "dotnet": "stub"}, "build_exit": 0, "test_exit": 0,
               "signed": False, "files": [{"name": n, "size": len(b), "sha256": hashlib.sha256(b).hexdigest()} for n, b in files.items()]}
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("result.json", json.dumps(doc))
            for n, b in files.items():
                z.writestr(f"files/{n}", b)
        return buf.getvalue()

    def close(self):
        self.http.shutdown()
        self.http.server_close()
