"""원격 실행 공급자. 모의 공급자는 파일에 상태를 남겨 서버가 죽어도 '외부'가 계속 있는 것처럼 동작한다."""
import hashlib
import io
import json
import os
import zipfile

import httpx

RANK = {"queued": 0, "in_progress": 1, "completed": 2}
MAX_ZIP = 100 * 1024 * 1024


class Refused(Exception):
    """보내지 않았거나, 상대가 분명히 거절했다. 외부에 생긴 실행이 없다."""


class Lost(Exception):
    """보냈지만 답을 받지 못했다. 실행이 생겼는지 알 수 없다."""


class Gone(Exception):
    """외부 실행 기록을 찾을 수 없다."""


def title(request_id) -> str:
    return f"hn {request_id}"


def _run(r) -> dict:
    """공급자의 실행 정보에서 쓰는 것만 고른다."""
    return {"id": str(r["id"]), "attempt": int(r["run_attempt"]), "status": r["status"] if r["status"] in RANK else "queued",
            "conclusion": r["conclusion"], "title": r["display_title"], "head_sha": r["head_sha"],
            "path": r["path"].split("@")[0], "event": r["event"], "repo": r["repository"]["full_name"]}


class Mock:
    """외부 호출이 없는 모의 공급자. 시나리오는 서버 설정(HN_REMOTE_SCENARIO)으로만 고른다."""
    mode = "mock"
    WORKFLOW_COMMIT = "a" * 40

    def __init__(self, path, scenario="ok"):
        self.path, self.scenario = path, scenario

    def _load(self):
        return json.loads(self.path.read_text()) if self.path.exists() else {"dispatches": 0, "lookups": 0, "runs": {}}

    def _save(self, s):
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(s, ensure_ascii=False))
        os.replace(tmp, self.path)

    def preflight(self, c) -> str:
        if self.scenario == "no_commit":
            raise Refused(f"원격 저장소에 커밋 {c['commit'][:12]}이 없습니다. 엔진은 push하지 않습니다")
        return self.WORKFLOW_COMMIT

    def dispatch(self, c):
        s = self._load()
        s["dispatches"] += 1
        if self.scenario != "lost_never":
            for n in range(2 if self.scenario == "twice" else 1):
                rid = str(7000 + len(s["runs"]) + 1)
                s["runs"][rid] = {"contract": c, "polls": 0, "cancelled": False, "visible_at": s["lookups"] + (3 if self.scenario == "lost_late" else 0)}
        self._save(s)
        if self.scenario.startswith("lost") or self.scenario == "twice":
            raise Lost("모의: 응답을 받지 못했습니다")
        return self._view(rid, s["runs"][rid])

    def _view(self, rid, r):
        c, sc = r["contract"], self.scenario
        done = r["cancelled"] and r["polls"] > 1 or r["polls"] >= 3 and sc != "slow"
        if sc == "reorder" and r["polls"] == 2:  # 늦게 도착한 옛 상태
            status = "queued"
        else:
            status = "completed" if done else "in_progress" if r["polls"] else "queued"
        conclusion = None if not done else "cancelled" if r["cancelled"] else "failure" if sc in ("build_fail", "test_fail") else "success"
        return _run({"id": rid, "run_attempt": 1, "status": status, "conclusion": conclusion, "display_title": title(c["request_id"]),
                     "head_sha": self.WORKFLOW_COMMIT, "path": c["workflow"]["path"], "event": "workflow_dispatch", "repository": {"full_name": c["repo"]}})

    def find(self, c, since):
        s = self._load()
        s["lookups"] += 1
        self._save(s)
        return [self._view(k, r) for k, r in s["runs"].items() if r["contract"]["request_id"] == c["request_id"] and r["visible_at"] < s["lookups"]]

    def get(self, c, run_id):
        s = self._load()
        if run_id not in s["runs"]:
            raise Gone(run_id)
        s["runs"][run_id]["polls"] += 1
        self._save(s)
        return self._view(run_id, s["runs"][run_id])

    def cancel(self, c, run_id):
        s = self._load()
        s["runs"][run_id].update(cancelled=True, polls=0)
        self._save(s)

    def result(self, c, run_id) -> bytes | None:
        sc = self.scenario
        if sc == "no_artifact":
            return None
        files = {} if sc == "build_fail" else {n: f"모의 산출물 {n} {c['commit']}".encode() for n in c["evidence"]["outputs"]}
        doc = {"schema": 1, "request_id": c["request_id"], "repository": c["repo"], "commit": "b" * 40 if sc == "other_commit" else c["commit"],
               "profile": c["profile"], "run_id": int(run_id), "run_attempt": 1,
               "runner": {"os": "모의 Windows", "image": "mock", "dotnet": "mock"}, "build_exit": int(sc == "build_fail"),
               "test_exit": None if sc == "build_fail" else int(sc == "test_fail"), "signed": False,
               "files": [{"name": n, "size": len(b), "sha256": hashlib.sha256(b).hexdigest()} for n, b in files.items()]}
        if sc == "missing_output":
            doc["files"] = doc["files"][1:]
            files.pop(c["evidence"]["outputs"][0])
        if sc == "tampered":
            files[c["evidence"]["outputs"][0]] += b"!"
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("result.json", json.dumps(doc, ensure_ascii=False))
            for n, b in files.items():
                z.writestr(f"files/{n}", b)
            if sc == "zip_slip":
                z.writestr("../../escape.txt", "x")
        return buf.getvalue()


class GitHub:
    """GitHub Actions REST. 승인된 연결 설정과 전용 토큰이 있을 때만 만든다. 시험에서는 루프백 스텁만 상대한다."""
    API = "https://api.github.com"

    def __init__(self, token, base=API, mode="live"):
        self.mode = mode
        self.http = httpx.Client(base_url=base, timeout=httpx.Timeout(30, connect=10), follow_redirects=False, trust_env=False,
                                 headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"})

    def _get(self, path, **params):
        r = self.http.get(path, params=params)
        if r.status_code == 404:
            raise Gone(path)
        r.raise_for_status()
        return r.json()

    def preflight(self, c) -> str:
        """보내기 전에 읽기만 해서 확인한다: 대상 커밋이 있는지, 실행될 워크플로의 내용이 검증한 것과 같은지."""
        try:
            repo, wf = c["repo"], c["workflow"]
            if self._get(f"/repos/{repo}/commits/{c['commit']}")["sha"] != c["commit"]:
                raise Refused("원격 저장소의 커밋이 요청과 다릅니다")
            ref = self._get(f"/repos/{repo}/commits/{wf['ref']}")["sha"]
            if self._get(f"/repos/{repo}/contents/{wf['path']}", ref=ref)["sha"] != wf["blob"]:
                raise Refused("원격 저장소의 워크플로가 검증한 내용과 다릅니다")
            return ref
        except Gone as e:
            raise Refused(f"원격 저장소에서 찾을 수 없습니다: {e}. 엔진은 커밋이나 워크플로를 올리지 않습니다")
        except (httpx.HTTPError, KeyError, ValueError) as e:
            raise Refused(f"보내기 전 확인에 실패했습니다({type(e).__name__})")

    def dispatch(self, c):
        name = c["workflow"]["path"].rsplit("/", 1)[1]
        try:
            r = self.http.post(f"/repos/{c['repo']}/actions/workflows/{name}/dispatches", json={
                "ref": c["workflow"]["ref"], "inputs": {"request_id": c["request_id"], "commit": c["commit"], "profile": c["profile"]}})
        except (httpx.ConnectError, httpx.ConnectTimeout) as e:
            raise Refused(f"연결하지 못해 보내지 않았습니다({type(e).__name__})")
        except httpx.HTTPError as e:
            raise Lost(type(e).__name__)
        if 400 <= r.status_code < 500:
            raise Refused(f"GitHub가 요청을 거절했습니다(HTTP {r.status_code})")
        if r.status_code >= 300:
            raise Lost(f"HTTP {r.status_code}")
        return None  # 실행 ID는 응답을 믿지 않고 항상 요청 ID로 찾아 대조한다

    def find(self, c, since):
        name = c["workflow"]["path"].rsplit("/", 1)[1]
        rows = self._get(f"/repos/{c['repo']}/actions/workflows/{name}/runs", event="workflow_dispatch", per_page=100,
                         created=f">={since[:10]}")["workflow_runs"]  # shortcut: 하루 100건까지만 본다. 전용 저장소에서 그보다 많이 돌리면 쪽을 넘긴다
        return [_run(r) for r in rows if r["display_title"] == title(c["request_id"])]

    def get(self, c, run_id):
        return _run(self._get(f"/repos/{c['repo']}/actions/runs/{int(run_id)}"))

    def cancel(self, c, run_id):
        r = self.http.post(f"/repos/{c['repo']}/actions/runs/{int(run_id)}/cancel")
        if r.status_code not in (202, 409):  # 409: 이미 끝나 취소할 것이 없다
            r.raise_for_status()

    def result(self, c, run_id) -> bytes | None:
        want = f"hn-result-{c['request_id']}"
        rows = [a for a in self._get(f"/repos/{c['repo']}/actions/runs/{int(run_id)}/artifacts", name=want)["artifacts"] if a["name"] == want and not a["expired"]]
        if len(rows) != 1:
            return None
        r = self.http.get(f"/repos/{c['repo']}/actions/artifacts/{int(rows[0]['id'])}/zip")
        if r.status_code != 302:
            r.raise_for_status()
            raise httpx.HTTPError("내려받을 주소를 받지 못했습니다")
        if self.mode == "live" and not r.headers["location"].startswith("https://"):
            raise httpx.HTTPError("내려받을 주소가 https가 아닙니다")
        # 저장소 밖의 임시 주소다. 토큰을 보내지 않는 새 연결로 받는다
        with httpx.stream("GET", r.headers["location"], timeout=60, follow_redirects=False, trust_env=False) as d:
            d.raise_for_status()
            buf = bytearray()
            for chunk in d.iter_bytes():
                buf += chunk
                if len(buf) > MAX_ZIP:
                    raise httpx.HTTPError("산출물이 너무 큽니다")
        return bytes(buf)
