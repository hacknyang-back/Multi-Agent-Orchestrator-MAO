"""STEP 6: 원격 빌드의 계약, 승인, 한 번만 보내기, 유실과 재시작, 결과 검증, 취소. 모의 공급자와 루프백 대역만 쓴다(외부 호출 0회)."""
import hashlib
import io
import json
import os
import re
import sqlite3
import stat
import time
import zipfile
from datetime import date

import pytest

from github_stub import HEAD, GitHubStub
from hacknyang import demo_target
from hacknyang.config import ROOT
from hacknyang.gitops import git
from hacknyang.remote import DRAFT, MAX_BYTES, Contract, Mismatch, RemoteConfig, unpack, workflow_blob
from test_audit import done, move_branch, statuses
from test_policy import edit, hnctl
from test_web import OVERFLOW, chromium, link, needs_browser  # noqa: F401 — chromium은 픽스처


def plan(server, task, expect=201, profile="dotnet-console"):
    return server.post(f"/tasks/{task}/remote", expect, profile=profile)


def runs(server, task):
    return server.get(f"/tasks/{task}/remote")["runs"]


def until(server, task, *states, timeout=20):
    end = time.time() + timeout
    while (r := runs(server, task)[0])["state"] not in states:
        assert time.time() < end, (r["state"], r["reason"], r["detail"])
        time.sleep(0.05)
    return r


def outside(server):
    """모의 '외부'에 실제로 생긴 일."""
    f = server.data / "remote-mock.json"
    return json.loads(f.read_text()) if f.exists() else {"dispatches": 0, "runs": {}}


def go(server, *states):
    task = done(server)
    r = plan(server, task)
    server.post(f"/remote/{r['id']}/approve")
    return task, until(server, task, *states)


# ── 계획과 계약 ──
def test_plan_shows_everything_and_sends_nothing(server):
    task = server.new_task()
    plan(server, task, 409)  # 확정하기 전에는 계획할 수 없다
    server.to_final(task)
    a = server.get(f"/tasks/{task}")["pending_approvals"][0]
    server.post(f"/approvals/{a['id']}/approve")
    server.wait(task, "succeeded")
    assert "허용된 프로필" in plan(server, task, 409, "powershell")["detail"]["message"]
    for extra in ("repo", "commit", "script", "workflow", "path", "ref"):
        assert server.http.post(f"/tasks/{task}/remote", json={"profile": "dotnet-console", extra: "x"}).status_code == 422
    r = plan(server, task)
    c = r["contract"]
    assert c["commit"] == git(server.repo, "rev-parse", f"hn-{task}") and c["tree"] == git(server.repo, "rev-parse", f"hn-{task}^{{tree}}")
    assert c["workflow"] == {"path": ".github/workflows/hn-build.yml", "ref": "main", "blob": workflow_blob()} and c["attempt"] == 1 and c["timeout_min"] == 15
    assert re.fullmatch("hnr-[0-9a-f]{32}", c["request_id"]) and r["mode"] == "mock" and "windows-latest" in r["resources"] and "요구사항과 모델 대화" in r["never"]
    assert server.get(f"/tasks/{task}")["prompt"] not in json.dumps(c, ensure_ascii=False) and str(server.data) not in json.dumps(c)
    plan(server, task, 409)  # 끝나지 않은 요청이 있으면 새로 만들지 않는다
    assert outside(server)["dispatches"] == 0 and runs(server, task)[0]["state"] == "planned"
    out = hnctl(server, "remote", "list", task).stdout
    assert "보내지 않는 것" in out and "※모의(외부 호출 없음)" in out and f"hnctl remote approve {r['id']}" in out
    server.post(f"/remote/{r['id']}/cancel")
    assert "이미 끝난" in server.post(f"/remote/{r['id']}/approve", 409)["detail"]["message"] and outside(server)["dispatches"] == 0
    server.post("/remote/none/approve", 404)
    server.post(f"/remote/{r['id']}/delete", 422)


def test_contract_refuses_anything_extra():
    ok = dict(schema=1, request_id="hnr-" + "0" * 32, task="t", attempt=1, repo="a/b", commit="1" * 40, tree="2" * 40,
              workflow={"path": "p", "ref": "main", "blob": "3" * 40}, profile="p", runner="windows-latest", timeout_min=15, policy_version="v",
              policy_hash="h", evidence={"outputs": ["x"], "require": ["commit"]})
    Contract(**ok)
    for bad in ({"script": "rm"}, {"commit": "main"}, {"commit": "1" * 39}, {"request_id": "x"}, {"timeout_min": 16}, {"step": "shell"}):
        with pytest.raises(ValueError):
            Contract(**{**ok, **bad})


def test_shipped_config_and_workflow_draft():
    import tomllib
    cfg = RemoteConfig.model_validate(tomllib.loads((ROOT / "remote.toml").read_text()))
    assert cfg.connection is None and {t.provider for t in cfg.target.values()} == {"mock"}, "배포 설정은 외부에 연결하지 않는다"
    for bad in ('repo = "a/b/c"', 'repo = "../x"', 'workflow = "../x.yml"'):
        key = bad.split(" = ")[0]
        with pytest.raises(ValueError):
            RemoteConfig.model_validate(tomllib.loads(re.sub(rf'^{key} = "[^"]*"', bad, (ROOT / "remote.toml").read_text(), flags=re.M)))
    text = DRAFT.read_text()
    body = "\n".join(line.split(" #")[0] for line in text.splitlines() if not line.startswith("#"))
    assert re.findall(r"^  (\w+):$", body.split("permissions:")[0], re.M) == ["workflow_dispatch"] and "contents: read" in body
    assert "secrets." not in body and ": write" not in body and not (ROOT / ".github").exists()
    assert all(re.search(r"@[0-9a-f]{40}$", u.strip()) for u in re.findall(r"uses: (.+)", body)) and "${{" not in body.split("입력 확인")[1].split("- uses")[0]
    for block in re.findall(r"run: \|\n((?: {10,}.*\n)+)", body):
        assert "${{" not in block, "입력을 명령에 끼워 넣지 않는다"


def test_windows_sample_repo(tmp_path):
    repo = demo_target.create(tmp_path / "w", demo_target.FILES | demo_target.WIN_FILES)
    names = git(repo, "ls-files").split()
    assert "win/SlugTool/SlugTool.csproj" in names and "win/SlugTool/Program.cs" in names
    assert "PackageReference" not in (repo / "win/SlugTool/SlugTool.csproj").read_text() and r'"a\tb"' in (repo / "win/SlugTool/Program.cs").read_text()


# ── 정상과 실패 ──
def test_approved_once_tracked_and_verified(server):
    task, r = go(server, "passed")
    server.post(f"/remote/{r['id']}/approve")  # 다시 눌러도 한 번만 보낸다
    assert outside(server)["dispatches"] == 1 and (r["external_id"], r["external_attempt"], r["conclusion"]) == ("7001", 1, "success")
    d = server.data / "remote" / r["id"]
    assert sorted(p.name for p in d.iterdir()) == ["SlugTool.dll", "SlugTool.exe", "result.json"] and not any(stat.S_IMODE(p.stat().st_mode) & 0o177 for p in d.iterdir())
    assert r["result"]["signed"] is False and {f["name"]: f["sha256"] for f in r["result"]["files"]}["SlugTool.exe"] == hashlib.sha256((d / "SlugTool.exe").read_bytes()).hexdigest()
    e = server.get(f"/tasks/{task}/evidence")
    assert statuses(e)["remote"] == "unverified" and "모의 원격" in next(i["note"] for i in e["items"] if i["key"] == "remote"), "모의 통과는 근거가 아니다"
    kinds = [x["data"].get("to") for x in server.events(task) if x["kind"] == "remote_state"]
    assert kinds == ["checking", "sending", "running", "collecting", "passed"]
    assert "[통과]" in hnctl(server, "remote", "list", task).stdout


@pytest.mark.server(HN_REMOTE_SCENARIO="build_fail")
def test_build_failure(server):
    _, r = go(server, "failed")
    assert r["reason"] == "build_failed" and r["result"]["build_exit"] == 1 and r["result"]["test_exit"] is None and r["result"]["files"] == []


@pytest.mark.server(HN_REMOTE_SCENARIO="test_fail")
def test_test_failure(server):
    _, r = go(server, "failed")
    assert r["reason"] == "test_failed" and (r["result"]["build_exit"], r["result"]["test_exit"]) == (0, 1)


@pytest.mark.parametrize("scenario,word", [("other_commit", "다른 실행의 결과"), ("missing_output", "필요한 산출물이 없습니다"), ("tampered", "해시가 다릅니다"),
                                           ("zip_slip", "허용하지 않는 경로"), ("no_artifact", "약속한 결과 파일이 없습니다")])
def test_bad_results_are_rejected(server, scenario, word):
    server.stop()
    server.start(HN_REMOTE_SCENARIO=scenario)
    _, r = go(server, "rejected")
    assert word in r["detail"] and r["conclusion"] == "success", "원격의 성공 표시만으로 통과시키지 않는다"
    assert not (server.data / "remote" / r["id"]).exists() and not list(server.data.parent.rglob("escape.txt"))


# ── 한 번만 보내기: 유실, 재시작, 순서 ──
@pytest.mark.server(HN_REMOTE_SCENARIO="lost_late")
def test_lost_reply_is_found_by_request_id(server):
    task, r = go(server, "passed")
    assert outside(server)["dispatches"] == 1 and any(e["kind"] == "remote_lost" for e in server.events(task))


@pytest.mark.server(HN_REMOTE_SCENARIO="lost_never")
def test_unidentified_request_stops_as_unknown(server):
    task, r = go(server, "unknown")
    assert r["reason"] == "not_found" and r["external_id"] is None
    plan(server, task, 409)
    server.post(f"/remote/{r['id']}/cancel", 409)
    server.post(f"/remote/{r['id']}/check")
    until(server, task, "unknown")
    server.stop()
    server.start()  # 재시작해도 다시 보내지 않는다
    assert until(server, task, "unknown")["state"] == "unknown" and outside(server)["dispatches"] == 1
    assert "hnctl remote abandon" in hnctl(server, "remote", "list", task).stdout
    server.post(f"/remote/{r['id']}/abandon")
    server.post(f"/remote/{r['id']}/abandon", 409)
    assert plan(server, task)["contract"]["attempt"] == 2, "사람이 닫은 뒤에만 새 요청을 만든다"


@pytest.mark.server(HN_REMOTE_SCENARIO="twice")
def test_two_runs_with_one_id_are_ambiguous(server):
    _, r = go(server, "unknown")
    assert r["reason"] == "ambiguous" and "7001" in r["detail"] and "7002" in r["detail"]


@pytest.mark.server(HN_REMOTE_SCENARIO="reorder")
def test_old_status_does_not_move_backwards(server):
    task, _ = go(server, "passed")
    assert [e["data"]["status"] for e in server.events(task) if e["kind"] == "remote_update"] == ["in_progress", "completed"]


@pytest.mark.parametrize("point,sent", [("remote_before_intent", 0), ("remote_before_send", 0), ("remote_after_send", 1)])
def test_server_death_never_sends_twice(server, point, sent):
    task = done(server)
    r = plan(server, task)
    server.stop()
    server.start(HN_CRASH_AT=point)
    try:
        server.http.post(f"/remote/{r['id']}/approve")
    except Exception:
        pass
    server.proc.wait(20)
    assert outside(server)["dispatches"] == sent
    server.start()
    if point == "remote_before_intent":  # 보낼 의도를 적기 전: 계획으로 돌아가고 다시 승인해야 한다
        assert until(server, task, "planned")["reason"] == "server_restart"
        server.post(f"/remote/{r['id']}/approve")
        until(server, task, "passed")
        assert outside(server)["dispatches"] == 1
    elif sent:
        assert until(server, task, "passed")["external_id"] == "7001" and outside(server)["dispatches"] == 1
    else:  # 의도는 적었지만 보냈는지 모른다: 찾아보고 없으면 미확인. 보내지 않는다
        assert until(server, task, "unknown")["reason"] == "not_found" and outside(server)["dispatches"] == 0


@pytest.mark.server(HN_REMOTE_SCENARIO="slow")
def test_restart_follows_the_same_run_and_cancel_is_confirmed(server):
    task, r = go(server, "running")
    server.kill9()
    server.start()
    assert until(server, task, "running")["external_id"] == r["external_id"]
    server.post(f"/remote/{r['id']}/cancel")
    server.post(f"/remote/{r['id']}/cancel")
    end = until(server, task, "cancelled")
    states = [e["data"].get("to") for e in server.events(task) if e["kind"] == "remote_state"]
    assert states[-2:] == ["cancel_requested", "cancelled"] and end["cancel_requested_at"] < end["ended_at"] and end["conclusion"] == "cancelled"
    assert outside(server)["dispatches"] == 1 and list(outside(server)["runs"]) == ["7001"], "외부 기록은 지우지 않는다"


@pytest.mark.server(HN_REMOTE_SCENARIO="slow")
def test_time_limit_cancels(server):
    if os.environ.get("HN_TEST_PG") == "1":
        pytest.skip("원장 파일을 직접 고치는 시험은 SQLite 전용")
    task, r = go(server, "running")
    server.stop()
    db = sqlite3.connect(server.data / "hacknyang.db")
    db.execute("UPDATE remote_runs SET sent_at='2020-01-01T00:00:00.000+00:00'")
    db.commit()
    db.close()
    server.start()
    assert until(server, task, "cancelled")["reason"] == "time_limit"


def test_run_limit_and_stale_plan(server):
    edit(server, "remote_runs_max = 3", "remote_runs_max = 1")
    server.post("/policy/apply")
    task = done(server)
    r = plan(server, task)
    p = server.data.parent / "policy.toml"
    p.write_text(p.read_text().replace('version = "t-', 'version = "u-').replace("remote_timeout_min = 15", "remote_timeout_min = 10"))
    server.post("/policy/apply")
    assert "바뀌었습니다" in server.post(f"/remote/{r['id']}/approve", 409)["detail"]["message"] and outside(server)["dispatches"] == 0
    r = plan(server, task)
    assert r["contract"]["timeout_min"] == 10
    server.post(f"/remote/{r['id']}/approve")
    until(server, task, "passed")
    assert "한도 1회" in plan(server, task, 409)["detail"]["message"] and outside(server)["dispatches"] == 1
    move_branch(server, task)
    assert "확정한 뒤 바뀌지 않은" in plan(server, task, 409)["detail"]["message"]


# ── 실제 어댑터: 승인 전에는 잠김, 루프백 대역으로 요청 형식 확인 ──
def use_github(server, extra=""):
    f = server.data.parent / "remote.toml"
    f.write_text(f.read_text().replace('provider = "mock"', 'provider = "github"') + extra)


def test_real_connection_is_locked(server):
    use_github(server)
    task = done(server)
    r = plan(server, task)
    assert r["mode"] == "live"
    d = server.post(f"/remote/{r['id']}/approve", 412)["detail"]
    assert d["code"] == "remote_not_ready" and "승인되지 않았습니다" in d["message"] and runs(server, task)[0]["state"] == "planned"
    key = server.data.parent / "gh.token"
    use_github(server, f'\n[connection]\napproved_by = "시험"\non = {date.today()}\ntoken_file = "{key}"\n')
    assert "승인되지 않았습니다" in server.post(f"/remote/{r['id']}/approve", 412)["detail"]["message"], "설정만으로는 열리지 않는다(HN_REMOTE=1도 필요)"
    server.stop()
    server.start(HN_REMOTE="1")
    assert "토큰 파일이 없습니다" in server.post(f"/remote/{r['id']}/approve", 412)["detail"]["message"]
    key.write_text("x")
    key.chmod(0o644)
    assert "0600" in server.post(f"/remote/{r['id']}/approve", 412)["detail"]["message"]
    key.write_text("\n")
    key.chmod(0o600)
    assert "비어 있습니다" in server.post(f"/remote/{r['id']}/approve", 412)["detail"]["message"] and server.events(task), "원장을 계속 읽을 수 있다"
    assert runs(server, task)[0]["sent_at"] is None


@pytest.fixture
def github(server):
    stub = GitHubStub()
    use_github(server)
    server.stop()
    server.env["HN_REMOTE_STUB"] = stub.url
    server.start()
    yield stub
    stub.close()


def test_github_requests_and_recovery(server, github):
    github.lose_reply = True  # 실행은 생겼지만 응답을 받지 못한 경우
    task, r = go(server, "running")
    sent = [q for q in github.requests if q[0] == "POST"]
    assert len(sent) == 1 and sent[0][1] == "/repos/example-owner/hn-poc-win/actions/workflows/hn-build.yml/dispatches"
    c = r["contract"]
    assert sent[0][3] == {"ref": "main", "inputs": {"request_id": c["request_id"], "commit": c["commit"], "profile": "dotnet-console"}}, "이것이 나가는 내용의 전부다"
    assert r["external_id"] == "9001" and r["workflow_commit"] == HEAD and r["mode"] == "stub"
    server.kill9()
    github.down = 3  # 추적이 잠시 끊겨도 같은 실행을 본다
    server.start()
    time.sleep(0.5)
    github.finish("9001")
    r = until(server, task, "passed")
    assert r["external_id"] == "9001" and len(github.dispatches) == 1 and r["result"]["runner"]["os"] == "대역 Windows"
    blob = next(q for q in github.requests if q[1].startswith("/blob/"))
    assert "Authorization" not in blob[2] and "authorization" not in blob[2], "내려받기 주소에는 토큰을 보내지 않는다"
    assert statuses(server.get(f"/tasks/{task}/evidence"))["remote"] == "unverified"


def test_github_preflight_blocks_before_sending(server, github):
    github.blob = "0" * 40
    task, r = go(server, "refused")
    assert "워크플로가 검증한 내용과 다릅니다" in r["detail"]
    github.blob, github.known_commits = workflow_blob(), {"main"}
    r = plan(server, task)
    server.post(f"/remote/{r['id']}/approve")
    assert "올리지 않습니다" in until(server, task, "refused")["detail"] and github.dispatches == []
    github.known_commits, github.reject = None, 403
    r = plan(server, task)
    server.post(f"/remote/{r['id']}/approve")
    r = until(server, task, "refused")
    assert r["reason"] == "provider_refused" and "403" in r["detail"]


def test_github_run_of_another_workflow_is_rejected(server, github):
    task, r = go(server, "running")
    github.runs["9001"]["head_sha"] = "d" * 40
    assert "head_sha" in until(server, task, "rejected")["detail"]


def test_refused_cancel_does_not_hide_the_result(server, github):
    """취소를 거절당해도 상태는 계속 읽는다. 이미 성공한 실행을 나중에 찾아도 실패로 적지 않는다."""
    task, r = go(server, "running")
    github.refuse_cancel = True
    server.post(f"/remote/{r['id']}/cancel")
    time.sleep(0.5)
    github.finish("9001")
    assert until(server, task, "passed")["conclusion"] == "success"
    assert sum("취소" in e["data"].get("note", "") for e in server.events(task) if e["kind"] == "remote_unreachable") == 1
    github.lose_reply = github.finish_at_once = True
    r = plan(server, task)
    server.post(f"/remote/{r['id']}/approve")
    assert until(server, task, "passed")["conclusion"] == "success"


def test_github_cancel(server, github):
    task, r = go(server, "running")
    server.post(f"/remote/{r['id']}/cancel")
    assert until(server, task, "cancelled")["conclusion"] == "cancelled" and github.requests[-1][0] in ("GET", "POST")
    assert "9001" in github.runs


# ── 압축 풀기 ──
C = {"request_id": "r", "repo": "a/b", "commit": "c", "profile": "p", "evidence": {"outputs": ["x.dll"]}}


def packed(names=None, doc=None, data=b"x"):
    d = {"schema": 1, "request_id": "r", "repository": "a/b", "commit": "c", "profile": "p", "run_id": 1, "run_attempt": 1,
         "runner": {"os": "o", "image": "i", "dotnet": "d"}, "build_exit": 0, "test_exit": 0, "signed": False,
         "files": [{"name": "x.dll", "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}], **(doc or {})}
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("result.json", json.dumps(d))
        for n in names or ["files/x.dll"]:
            z.writestr(n, data)
    return buf.getvalue()


def test_unpack_refuses_hostile_archives(tmp_path):
    run = {"id": "1", "attempt": 1}
    assert unpack(packed(), tmp_path / "ok", C, run)["files"][0]["name"] == "x.dll"
    link_ = zipfile.ZipInfo("files/x.dll")
    link_.external_attr = (stat.S_IFLNK | 0o777) << 16
    for names in (["/etc/x"], ["files/../x.dll"], ["files/a/b"], ["files\\x.dll"], ["files/.x"], ["x.dll"], [link_], ["files/x.dll", "files/y.dll"]):
        with pytest.raises(Mismatch):
            unpack(packed(names), tmp_path / "bad", C, run)
    for doc in ({"signed": True}, {"run_id": 2}, {"run_attempt": 2}, {"commit": "z"}, {"files": []}, {"extra": 1}, {"build_exit": "0"}):
        with pytest.raises(Mismatch):
            unpack(packed(doc=doc), tmp_path / "bad", C, run)
    with pytest.raises(Mismatch):
        unpack(b"not a zip", tmp_path / "bad", C, run)
    with pytest.raises(Mismatch, match="너무 많거나"):
        unpack(packed(data=b"0" * (MAX_BYTES + 1)), tmp_path / "bad", C, run)
    with pytest.raises(Mismatch):  # 우리 기록과 이름이 같은 산출물
        unpack(packed(["files/result.json"], {"files": [{"name": "result.json", "size": 1, "sha256": hashlib.sha256(b"x").hexdigest()}], "build_exit": 1}),
               tmp_path / "bad", C, run)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_LZMA) as z:
        z.writestr("result.json", b"{}" * 100)
    lz = bytearray(buf.getvalue())
    lz[45:60] = b"\xff" * 15
    with pytest.raises(Mismatch, match="풀 수 없습니다"):
        unpack(bytes(lz), tmp_path / "broken", C, run)
    broken = bytearray(packed(data=b"x" * 100))
    at = broken.find(b"files/x.dll") + len("files/x.dll")
    broken[at:at + 4] = b"\xff" * 4
    with pytest.raises(Mismatch, match="풀 수 없습니다"):
        unpack(bytes(broken), tmp_path / "broken", C, run)
    assert not (tmp_path / "bad").exists()


# ── 연결 해제와 화면 ──
def test_local_work_continues_without_remote(server):
    (server.data.parent / "remote.toml").unlink()
    server.stop()
    server.start()
    task = done(server)
    assert server.get(f"/tasks/{task}/remote") == {"available": False, "profiles": [], "mode": None, "runs": []}
    assert "설정되어 있지 않습니다" in plan(server, task, 409)["detail"]["message"] and statuses(server.get(f"/tasks/{task}/evidence"))["result"] == "pass"


@needs_browser
def test_remote_on_screen(server, chromium):  # noqa: F811
    task = done(server)
    p = chromium.page(link(server, task), width=360, height=740)
    p.see("원격 빌드")
    p.click("dotnet-console 빌드 계획")
    p.see("보내지 않는 것")
    assert p.js(OVERFLOW.replace("WIDTH", "360")) == [] and outside(server)["dispatches"] == 0
    if out := os.environ.get("HN_SHOT_DIR"):
        p.shot(f"{out}/remote-plan.png")
    p.click("승인하고 모의 실행")
    p.see("산출물의 이름, 크기, 해시를 확인했습니다")
    p.see("모의 원격 실행 7001")
    p.size(1280, 900)
    if out:
        p.shot(f"{out}/remote.png")
    assert p.js(OVERFLOW.replace("WIDTH", "1280")) == [] and p.problems() == []
