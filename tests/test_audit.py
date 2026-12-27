"""STEP 5: 예약과 정산, 사용량 집계, 시간·개입, 증거 목록, 평가 후 변경과 재검증, 효율 비교. 유료 호출 0회."""
import asyncio
import hashlib
import json
import os
import re
import shutil
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from hacknyang import compare
from hacknyang.budget import DEFAULTS, Budget, Busy, Exhausted, Held
from hacknyang.config import ROOT
from hacknyang.gitops import git
from hacknyang.ledger import Ledger, now, tally
from test_policy import edit, hnctl, run_theme
from test_recovery import finish
from test_web import OVERFLOW, chromium, link, needs_browser  # noqa: F401 — chromium은 픽스처


def same_totals(server, task) -> bool:
    """사용량 화면의 합계(이벤트에서 계산)와 예산의 합계(호출 표)가 같은지."""
    t = server.get(f"/tasks/{task}")
    held = sum(c["reserved_usd"] for c in t["budget"]["unknown"])
    assert round(t["budget"]["scopes"][0]["spent_usd"] - held, 4) == round(t["usage"]["cost_usd"] or 0, 4), (t["budget"], t["usage"])
    return True


# ── 고정 입력: 집계 ──
def use(seq, call, total, session="s", step="design", source="sdk", **tokens):
    return {"seq": seq, "step": step, "kind": "usage",
            "data": {"call_id": call, "session_id": session, "cost_usd": total, "source": source, "tokens": tokens or None}}


def test_tally_fixed_inputs():
    u = tally([use(1, "a", 0.10, input_tokens=10, cache_read_input_tokens=5), use(2, "b", 0.25, input_tokens=7)])
    assert u["cost_usd"] == 0.25 and u["tokens"] == {"input_tokens": 17, "cache_read_input_tokens": 5}, "누적값은 차이만, 캐시 토큰은 따로"
    u = tally([use(1, "a", 0.10, input_tokens=10), use(2, "a", 0.10, input_tokens=10)])
    assert (u["calls"], u["cost_usd"], u["tokens"]["input_tokens"]) == (1, 0.10, 10), "같은 호출의 보고가 두 번 와도 한 번"
    u = tally([use(1, "a", 0.30), use(2, "b", 0.05)])
    assert u["cost_usd"] == 0.35, "누적값이 줄었으면 새로 센 것이므로 더한다"
    u = tally([use(1, "a", 0.10), use(2, "b", None, source="interrupted")])
    assert u["cost_usd"] == 0.10 and u["cost_unknown"] and u["by_source"]["interrupted"] is None, "모르는 값은 0이 아니라 미확인"
    u = tally([use(1, "b", None, source="interrupted"), {"seq": 2, "step": "design", "kind": "cost_settled", "data": {"call_id": "b", "cost_usd": 0.2}}])
    assert not u["cost_unknown"] and u["by_source"]["manual"] == 0.2 and u["calls"] == 1
    u = tally([use(1, "a", 0.1, "s1", "code_review"), use(2, "b", 0.2, "s2", "req_review")])
    assert u["cost_usd"] == 0.3 and u["by_step"]["req_review"]["cost_usd"] == 0.2, "역할별 세션은 서로의 누적에 섞이지 않는다"
    assert tally([])["cost_usd"] is None


# ── 고정 입력: 예약과 정산 ──
@pytest.fixture
def book(tmp_path):
    led = Ledger(tmp_path / "l.db")
    for t in ("t1", "t2"):
        led.db.execute("INSERT INTO tasks(id,target,prompt,live,state,base_commit,created_at,updated_at) VALUES(?,'demo','p',1,'running','b','','')", (t,))
    return led, Budget(led)


def reserve(book, task="t1", mode="live", **opts):
    led, b = book
    return b.reserve(led.task(task), "code_review", 0, 1, mode, {**DEFAULTS, **opts})


def settle(book, call, total, session="s", seq=1):
    led, b = book
    with led.tx() as db:
        db.execute("UPDATE calls SET session_id=? WHERE id=?", (session, call))
        return b.settle(db, call, total, "sdk", seq)


def test_reservations_do_not_overlap(book):
    (a, x), (b, y), (c, z) = (reserve(book) for _ in range(3))
    assert (x, y, z) == (0.4, 0.4, 0.2), "남은 금액까지만 예약한다"
    with pytest.raises(Busy):  # 다 쓴 것이 아니라 잡아 둔 것이다
        reserve(book)
    assert settle(book, a, 0.05) == 0.05
    assert reserve(book)[1] == 0.35, "정산하면 남은 예약이 풀린다"
    assert reserve(book, mode="mock")[1] == 0.4, "모의 값은 실제 예산을 쓰지 않는다"


def test_spent_money_is_not_waited_for(book):
    a, b = reserve(book)[0], reserve(book)[0]
    settle(book, a, 1.0)
    with pytest.raises(Exhausted) as e:
        reserve(book)
    assert not isinstance(e.value, Busy), "기다려도 풀리지 않는 것을 기다리면 영영 멈춘다"


def test_concurrent_reservations_from_two_connections(book, tmp_path):
    """서로 다른 연결이 동시에 예약해도 합계가 한도를 넘지 않는다."""
    def grab(_):
        led = Ledger(tmp_path / "l.db")
        try:
            return Budget(led).reserve(led.task("t1"), "x", 0, 1, "live", DEFAULTS)[1]
        except Exhausted:
            return 0
    with ThreadPoolExecutor(8) as pool:
        got = list(pool.map(grab, range(8)))
    assert round(sum(got), 6) == 1.0 and sorted(got)[-3:] == [0.2, 0.4, 0.4]


def test_settlement_uses_the_increase_and_is_idempotent(book):
    a, b, c = (reserve(book, call_usd=0.2)[0] for _ in range(3))
    assert settle(book, a, 0.10, seq=1) == 0.10 and settle(book, b, 0.25, seq=2) == 0.15
    assert settle(book, b, 0.25, seq=3) == 0.15, "같은 보고가 다시 와도 같다"
    assert settle(book, c, 0.05, seq=4) == 0.05, "누적값이 줄었으면 전액"
    led, bud = book
    assert bud.view(led.task("t1"), "live", DEFAULTS)["scopes"][0]["spent_usd"] == 0.30


def test_project_budget_spans_tasks(book):
    led, b = book
    settle(book, reserve(book, "t1")[0], 0.3)
    opts = {"project_budget_usd": 0.5}
    assert reserve(book, "t2", **opts)[1] == 0.2
    with pytest.raises(Exhausted, match="프로젝트"):
        reserve(book, "t2", **opts)


def test_unknown_keeps_the_reservation_and_no_call_releases_it(book):
    led, b = book
    a, c = reserve(book)[0], reserve(book)[0]
    with led.tx() as db:
        b.close(db, led.one("SELECT * FROM calls WHERE id=?", c), called=False)
        b.close(db, led.one("SELECT * FROM calls WHERE id=?", a), called=True)
    assert b.view(led.task("t1"), "live", DEFAULTS)["scopes"][0]["spent_usd"] == 0.4
    with pytest.raises(Held, match=a):
        reserve(book)
    assert reserve(book, "t2")[1] == 0.4, "다른 작업은 막지 않는다"


# ── 흐름 속 예산(모의 값) ──
@pytest.mark.server(scenario="always_fail")
def test_alert_then_stop_at_the_limit(server):
    """모의 호출 하나는 0.01 USD. 한도 0.03이면 설계·구현·재작업 1회 뒤에 멈춘다."""
    edit(server, "budget_usd = 1.0 ", "budget_usd = 0.03 ")
    server.post("/policy/apply")
    t, _ = run_theme(server, "demo", task := server.new_task())
    assert (t["state"], t["reason"]) == ("stopped", "budget_exhausted") and t["usage"]["calls"] == 3 and same_totals(server, task)
    alerts = [e["data"] for e in server.events(task) if e["kind"] == "budget_alert"]
    assert len(alerts) == 1 and alerts[0]["scope"] == "작업", "경보는 한 번"
    server.post(f"/tasks/{task}/resume")
    assert server.wait(task, "stopped")["usage"]["calls"] == 3, "재개해도 새 호출은 없다"
    out = hnctl(server, "status", task).stdout
    assert "경보점 초과" in out and "0.0300 사용" in out


def test_metrics_split_time_and_count_people(server):
    task = server.new_task()
    server.pending(task, "tool")
    time.sleep(0.3)  # 시간은 0.1초 단위로 센다. 바로 답하면 승인 대기가 0.0이 된다
    server.post(f"/tasks/{task}/pause")
    server.post(f"/tasks/{task}/resume")
    server.to_final(task)
    finish(server, task)
    t = server.get(f"/tasks/{task}")
    m = t["metrics"]
    parts = m["active_s"] + m["approval_wait_s"] + m["stopped_s"] + m["queued_s"]
    assert abs(parts - m["elapsed_s"]) < 0.5 and m["approval_wait_s"] > 0
    assert m["interventions"] == {"승인": 2, "거절": 1, "재작업 요청": 0, "중단": 1, "재개": 1, "취소": 0, "비용 확인": 0} and m["interventions_total"] == 5
    assert set(m["role_s"]) == {"design", "implement", "code_review", "req_review"} and same_totals(server, task)


# ── 증거와 평가 후 변경 ──
def done(server):
    task = server.new_task()
    server.to_final(task)
    finish(server, task)
    return task


def statuses(e):
    return {i["key"]: i["status"] for i in e["items"]}


def test_manifest_matches_git_and_hides_secrets(server):
    task = server.post("/tasks", 201, target="demo", task="slugify 추가. 참고: sk-ant-api03-AAAAAAAAAAAA ghp_" + "a" * 36)["id"]
    server.to_final(task)
    finish(server, task)
    d = server.data / "evidence" / task
    m = json.loads((d / "manifest.json").read_text())
    blob = git(server.repo, "show", f"hn-{task}:src/textkit/slugify.py", raw=True).encode()
    assert m["artifacts"] == [{"path": "src/textkit/slugify.py", "sha256": hashlib.sha256(blob).hexdigest(), "bytes": len(blob)}]
    assert m["commit"] == git(server.repo, "rev-parse", f"hn-{task}") and m["test"]["tree"] == m["tree"] and m["test"]["command"][:3] == ["python", "-m", "pytest"]
    assert [a["by"] for a in m["approvals"]] == ["사람"] * 3 and m["accepted_risks"] and m["not_run"] and m["policy"]["version"]
    for f in d.iterdir():
        assert "sk-ant-api03" not in f.read_text() and "ghp_" not in f.read_text() and f.stat().st_mode & 0o077 == 0
    e = server.get(f"/tasks/{task}/evidence")
    assert statuses(e) == {"result": "pass", "test": "pass", "policy": "pass", "review": "unverified", "approval": "pass", "evidence": "pass", "remote": "unverified"}
    assert not e["ready"] and "독립 검토 미검증" in e["note"], "모의 검토는 근거가 아니므로 준비 완료로 표시하지 않는다"


def test_ready_only_when_every_required_item_passes(server):
    edit(server, 'required_evidence = ["result", "test", "policy", "review", "approval", "evidence"]', 'required_evidence = ["result", "test", "policy", "approval", "evidence"]')
    server.post("/policy/apply")
    task = done(server)
    assert server.get(f"/tasks/{task}/evidence")["ready"]
    assert "릴리스 준비 : 완료" in hnctl(server, "evidence", task).stdout
    (server.data / "evidence" / task / "manifest.json").unlink()
    e = server.get(f"/tasks/{task}/evidence")
    assert not e["ready"] and statuses(e)["evidence"] == "unverified"


def test_tampered_and_swapped_evidence(server):
    a, b = done(server), done(server)
    fa, fb = (server.data / "evidence" / t / "manifest.json" for t in (a, b))
    keep = fa.read_bytes()
    fa.write_bytes(keep + b"\n")
    item = next(i for i in server.get(f"/tasks/{a}/evidence")["items"] if i["key"] == "evidence")
    assert (item["status"], item["original"], item["content"]) == ("changed", False, True), "원문 일치와 내용 검증은 따로 표시한다"
    shutil.copy(fb, fa)
    item = next(i for i in server.get(f"/tasks/{a}/evidence")["items"] if i["key"] == "evidence")
    assert item["status"] == "changed" and "다른 결과물의 증거" in item["note"] and b in item["note"]
    assert "[평가 후 변경] 증거 목록" in hnctl(server, "evidence", a).stdout


def move_branch(server, task, text="\n# 손으로 고친 줄\n", path="src/textkit/slugify.py"):
    """확정한 뒤 사람이 브랜치에 커밋을 더한 상황."""
    wt = server.data.parent / f"w-{task}"
    git(server.repo, "worktree", "add", str(wt), f"hn/{task}")
    f = wt / path
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text((f.read_text() if f.exists() else "") + text)
    git(wt, "add", "-A")
    git(wt, "commit", "-q", "-m", "손으로 고침")
    git(server.repo, "worktree", "remove", "--force", str(wt))


def test_nul_byte_reaches_the_final_approval_as_text(server):
    """NUL이 든 파일도 최종 승인 화면까지 글자로 간다(PostgreSQL에서도)."""
    move_branch(server, task := done(server), "# 손으로 고친 줄\nevil()\n\x00\n", "src/nul.txt")
    v = server.post(f"/tasks/{task}/verify", 201)["id"]
    a = server.pending(v, "final")
    assert "+evil()\n+\x00" in a["summary"]["diff"]
    server.post(f"/approvals/{a['id']}/approve")
    server.wait(v, "succeeded")


def test_a_huge_file_cannot_push_other_changes_out(server):
    """큰 파일이 있어도 다른 파일의 변경은 온전히 보이고, 잘린 파일은 승인 화면 맨 위에 이름으로 알린다."""
    move_branch(server, task := done(server), "\x00가나다\n" * 40_000, "assets/logo.png")
    move_branch(server, task, "\nUNSEEN_CHANGE = True\n")
    s = server.pending(server.post(f"/tasks/{task}/verify", 201)["id"], "final")["summary"]
    assert "+UNSEEN_CHANGE = True" in s["diff"] and len(s["diff"]) < 101_000
    assert "assets/logo.png" in s["warnings"][0] and "slugify" not in s["warnings"][0] and "--text" in s["warnings"][0]


def test_many_files_stay_within_the_limit():
    from hacknyang.gitops import fit
    one = lambda name, body: f"diff --git a/{name} b/{name}\n{body}\n"  # noqa: E731
    full = "".join(one(f"d {i}/b/x.py", "+diff --git a/q b/q" * 20) for i in range(5000))
    text, cut = fit(full, 100_000)
    assert 90_000 < len(text) < 101_000 and fit("짧음", 10) == ("짧음", "")
    shown, gone = text.count("diff --git a/d "), int(re.search(r"전혀 보이지 않는 파일 (\d+)개: d \d+/b/x.py, ", cut)[1])
    assert shown + gone == 5000 and cut.startswith("전혀"), "통째로 빠진 파일을 먼저, 따로 센다"


def test_repo_settings_cannot_blind_the_checks(engine):
    """대상 저장소의 표시 설정이 검사와 승인 화면의 diff 모양을 바꾸지 못한다."""
    from hacknyang import gitops
    repo, wt = engine.cfg.target("demo")["repo"], engine.worktree("t1")
    (wt / "한글.py").write_text("evil = 1\n")
    (wt / "lib").mkdir()
    (wt / "lib/big.py").write_text("x\n" * 2000)
    tree, base = gitops.tree_hash(repo, wt), engine.led.task("t1")["base_commit"]
    plain = gitops.diff(repo, base, tree)
    for k, v in {"color.ui": "always", "color.diff": "always", "diff.noprefix": "true", "diff.mnemonicPrefix": "true", "diff.context": "0", "diff.wordRegex": "."}.items():
        git(repo, "config", k, v)
    assert gitops.added_lines(repo, base, tree, "한글.py") == [(1, "evil = 1")]
    assert gitops.diff(repo, base, tree) == plain and "b/한글.py" in plain
    git(repo, "config", "submodule.mod.path", "mod")
    git(repo, "config", "submodule.mod.ignore", "all")
    (Path(repo) / ".gitmodules").write_text('[submodule "mod"]\n\tpath = mod\n\turl = x\n\tignore = all\n')
    moved = []
    for sha in ("1" * 40, "2" * 40):  # 서브모듈이 가리키는 커밋만 바뀐 경우
        git(repo, "update-index", "--add", "--cacheinfo", f"160000,{sha},mod")
        moved.append(git(repo, "write-tree"))
    assert gitops.changed_paths(repo, *moved) == ["mod"] and "+Subproject commit 2222" in gitops.diff(repo, *moved)
    assert gitops.fit(plain, 2000)[1] == "일부만 보이는 파일 1개: lib/big.py"


def test_changed_result_needs_a_new_verification(server):
    task = done(server)
    move_branch(server, task)
    e = server.get(f"/tasks/{task}/evidence")
    s = statuses(e)
    assert {s[k] for k in ("result", "test", "policy", "approval")} == {"changed"} and not e["ready"], "이전 판정은 지금 결과물의 근거가 아니다"
    assert "[평가 후 변경] 시험" in hnctl(server, "evidence", task).stdout
    v = server.post(f"/tasks/{task}/verify", 201)["id"]
    assert server.post(f"/tasks/{task}/verify", 201)["id"] == v, "진행 중인 재검증은 하나"
    final = server.pending(v, "final")
    assert "손으로 고친 줄" in final["summary"]["diff"] and statuses(server.get(f"/tasks/{task}/evidence"))["test"] == "changed", "끝나기 전에는 풀리지 않는다"
    steps = {x["step"] for x in server.get(f"/tasks/{v}")["steps"]}
    assert "design" not in steps and "implement" not in steps and "test" in steps
    server.post(f"/approvals/{final['id']}/approve")
    server.wait(v, "succeeded")
    e = server.get(f"/tasks/{task}/evidence")
    assert e["verified_by"] == v and {statuses(e)[k] for k in ("result", "test", "policy", "approval", "evidence")} == {"pass"}
    move_branch(server, task, "\n# 또 고침\n")
    assert statuses(server.get(f"/tasks/{task}/evidence"))["test"] == "changed", "또 바뀌면 다시 막힌다"


def test_verification_still_obeys_the_policy(server):
    """손으로 보호 경로를 바꾼 결과물은 재검증으로도 통과하지 못한다."""
    task = done(server)
    move_branch(server, task, path="tests/test_spaces.py")
    v = server.post(f"/tasks/{task}/verify", 201)["id"]
    assert server.wait(v, "stopped")["reason"] == "policy_denied" and statuses(server.get(f"/tasks/{task}/evidence"))["test"] == "changed"


def test_rule_change_marks_the_policy_item(server):
    task = done(server)
    edit(server, "budget_usd = 1.0 ", "budget_usd = 0.9 ", "t-2")
    server.post("/policy/apply")
    assert statuses(server.get(f"/tasks/{task}/evidence"))["policy"] == "pass", "규칙과 무관한 설정은 판정을 무효로 하지 않는다"
    p = server.data.parent / "policy.toml"
    p.write_text(p.read_text().replace('version = "t-2"', 'version = "t-3"').replace('"secrets/"]', '"secrets/", "*.p12"]'))
    server.post("/policy/apply")
    assert statuses(server.get(f"/tasks/{task}/evidence"))["policy"] == "changed"
    v = server.post(f"/tasks/{task}/verify", 201)["id"]
    server.post(f"/approvals/{server.pending(v, 'final')['id']}/approve")
    server.wait(v, "succeeded")
    assert statuses(server.get(f"/tasks/{task}/evidence"))["policy"] == "pass"


def test_unfinished_task_cannot_be_verified(server):
    task = server.new_task()
    server.pending(task)
    server.post(f"/tasks/{task}/verify", 409)
    assert server.get(f"/tasks/{task}/evidence")["items"] == []


def test_settling_is_for_the_terminal_only(server):
    from test_web import session
    assert session(server).post("/calls/x/settle", json={"usd": 0}).status_code == 403
    assert server.http.post("/calls/x/settle", json={"usd": 0}).status_code == 404


# ── 효율 비교 ──
def test_comparison_withholds_conclusions(server):
    base = {**compare.TEMPLATE, "label": "단일", "base_commit": "b", "task": "t", "test": "x", "cost_source": "sdk", "elapsed_s": 10, "active_s": 8,
            "reworks": 0, "interventions": 1, "input_tokens": 5, "output_tokens": 5, "cost_usd": 0.1, "regressions": 0}
    r = compare.compare(base, {**base, "label": "여럿", "elapsed_s": 15})
    assert r["rows"][0]["difference"] == 5 and not r["conclusion"].startswith("유보")
    for change in ({"base_commit": "c"}, {"cost_source": "mock"}, {"elapsed_s": None}, {"cost_usd": None}):
        r = compare.compare(base, {**base, "label": "여럿", **change})
        assert r["conclusion"].startswith("유보"), change
    r = compare.compare({**base, "cost_source": "subscription"}, {**base, "label": "여럿"})
    assert next(x for x in r["rows"] if x["item"] == "비용(USD)")["difference"] is None, "구독 비용과 API 추정액은 비교하지 않는다"
    rec = compare.of_task(server.get(f"/tasks/{done(server)}"))
    assert rec["cost_source"] == "mock" and "모의 값" in compare.compare(base, rec)["conclusion"]


# ── 화면 ──
@needs_browser
def test_trust_on_screen(server, chromium):  # noqa: F811
    task = done(server)
    p = chromium.page(link(server, task), width=360, height=740)
    for text in ("검증 상태", "릴리스 준비 안 됨", "모의 워커의 검토라 근거가 되지 않습니다", "작업 예산 1 USD 중 0.0400 USD 사용", "사람의 개입"):
        p.see(text)
    assert p.js(OVERFLOW.replace("WIDTH", "360")) == []
    move_branch(server, task)
    p.goto("about:blank")
    p.until("location.href === 'about:blank'")
    from test_web import web_origin
    p.goto(f"{web_origin(server)}/#/t/{task}")
    p.see("평가 후 변경")
    p.size(1280, 900)
    if out := os.environ.get("HN_SHOT_DIR"):
        p.shot(f"{out}/trust.png")
    p.click("지금 내용으로 다시 검증")
    p.see("의 재검증")
    p.see("이 결과를 확정할까요?")
    p.click("승인")
    p.see("확정된 결과")
    p.js(f"location.hash = '#/t/{task}'")
    p.see("에서 새로 검증했습니다")
    assert "평가 후 변경" not in p.text() and p.problems() == []


def test_old_ledger_without_calls_still_opens(tmp_path):
    """STEP 4까지의 원장도 그대로 열리고 사용량이 계산된다."""
    from hacknyang.ledger import MIGRATIONS
    f = tmp_path / "l.db"
    db = sqlite3.connect(f)
    for sql in MIGRATIONS[:4]:
        db.executescript(sql)
    db.execute("PRAGMA user_version=4")
    db.execute("INSERT INTO tasks(id,target,prompt,live,state,base_commit,created_at,updated_at) VALUES('t','demo','p',0,'succeeded','b','','')")
    for seq, total in ((1, 0.01), (2, 0.02)):
        db.execute("INSERT INTO events VALUES('t',?,1,'','agent','usage','implement',?)", (seq, json.dumps({"session_id": "s", "cost_usd": total, "source": "mock", "tokens": {"input_tokens": 1}})))
    db.commit()
    db.close()
    u = Ledger(f).usage("t")
    assert (u["calls"], u["cost_usd"], u["tokens"]) == (2, 0.02, {"input_tokens": 2})


# ── 커밋 보안 검토에서 나온 것 ──
PEM = "-----BEGIN PRIVATE KEY-----\n" + ("A" * 64 + "\n") * 3 + "-----END PRIVATE KEY-----"


def test_redaction_hides_keys_only_and_keeps_json(tmp_path):
    led = Ledger(tmp_path / "l.db")
    code = "-----BEGIN PRIVATE KEY-----\nimport os\nos.system('x')\n-----END PRIVATE KEY-----"
    assert led.redact(code) == code and not led.has_secret(code), "키가 아닌 글을 가려서 승인 화면을 속일 수 없다"
    styles = {"주석": "# {}", "슬래시": "// {}", "따옴표": '"{}\\n"', "작은따옴표": "'{}',", "탭": "\t{}", "diff": "+    {}", "블록": " * {}", "JSON": '\\"{}\\"'}
    for style in styles.values():
        for key in (PEM, PEM.replace("\n-----END", "\nQUJDRA==\n-----END")):
            text = "\n".join(style.format(x) for x in key.split("\n"))
            out = json.loads(led.redact(json.dumps({"a": text, "b": "뒤"})))
            assert led.has_secret(text) and out["b"] == "뒤" and "A" * 16 not in out["a"] and "QUJDRA" not in out["a"], style
    for text in (PEM, "\\" + PEM, repr(PEM), PEM.replace("\n", "\n+"), PEM.replace("\n", "\r\n"), "-----BEGIN RSA PRIVATE KEY-----"):
        out = json.loads(led.redact(json.dumps({"a": text, "b": "뒤"})))
        assert out["b"] == "뒤" and "A" * 64 not in out["a"]


def test_whatever_redaction_hides_is_also_refused(tmp_path):
    """지우는 규칙과 막는 규칙이 어긋나면, 사람이 보지 못한 줄을 승인하게 된다."""
    led = Ledger(tmp_path / "l.db")
    code = "verifyCertificates=False\nallowAnonymousLogin=True\n"
    for text in ("# -----BEGIN PRIVATE KEY-----\n" + "# Proc-Type: a\n" * 18 + code,       # 앞에 머리글을 채워 검사 범위 밖으로 민다
                 '-----BEGIN PRIVATE KEY-----' + '"\n"Proc-Type: a' * 18 + '"\n"' + code,  # 원문에는 안 걸리고 JSON으로 적을 때만 지워진다
                 PEM.replace("PRIVATE KEY", "PGP PRIVATE KEY BLOCK")):
        shown = json.dumps({"preview": text}, ensure_ascii=False)
        assert led.redact(shown) != shown and led.has_secret(text), text[:60]
    for prefix in ("E     {}", "E   {}"):  # pytest가 비교 실패를 보여 주는 모양
        text = "\n".join(prefix.format(x) for x in PEM.split("\n"))
        assert "A" * 16 not in led.redact(text) and "A" * 16 not in led.redact(json.dumps(text))
    for sep in "\t→":  # 파일 읽기 도구의 줄 번호
        numbered = "\n".join(f"{n:6}{sep}{x}" for n, x in enumerate(PEM.split("\n"), 1))
        assert "A" * 16 not in led.redact(numbered) and "A" * 16 not in led.redact(json.dumps(numbered, ensure_ascii=False)), repr(sep)


def test_web_tokens_are_hidden_wherever_they_stand(tmp_path):
    """머리 안에 eyJ가 또 있어도(JSON 속 JSON), 앞에 글자가 붙어 있어도 내용과 서명을 가린다."""
    led = Ledger(tmp_path / "l.db")
    body, sign = "eyJzdWIiOiJndXJ1In0", "c2lnbmF0dXJlLXZhbHVl"
    for head in ("eyJhbGciOiJIUzI1NiJ9", "eyJhbGciOiJFUzI1NiIsImp3ayI6eyJrdHkiOiJFQyJ9fQ", "eyJhbGciOiAieyJhIn0"):
        for before in ("", "token=", "\n", "\x1b[0m"):
            text = f"{before}{head}.{body}.{sign} 끝"
            for shown in (led.redact(text), led.redact(json.dumps({"a": text}))):
                assert body not in shown and sign not in shown, text
            assert led.has_secret(text)


def test_redaction_time_is_bounded(tmp_path):
    """러너가 보낸 글로 서버를 오래 붙잡을 수 없다(원장 쓰기 트랜잭션 안에서 돈다)."""
    led = Ledger(tmp_path / "l.db")
    unit = "-----BEGIN PRIVATE KEY-----\n" + "A" * 16 + "\n" + (("/" * 15 + "\n") * 8)[:120]
    for text in (unit * (200_000 // len(unit)), "-----BEGIN PRIVATE KEY-----" * 7000, "-----BEGIN PRIVATE KEY-----" + "/" * 200_000,
                 "-----BEGIN PRIVATE KEY-----" + ("\n" + "1" * 6) * 28_000, "eyJ" * 70_000, "eyJ.eyJ" * 30_000, "eyJ.eyJ" + "eyJ" * 70_000):
        t = time.process_time()
        led.redact(text)
        led.has_secret(text)
        assert time.process_time() - t < 0.5, text[:80]


@pytest.fixture
def engine(tmp_path):
    """서버 없이 엔진만. 저장소에는 키 표시가 든 설정 파일이 이미 있다."""
    from hacknyang import demo_target, gitops
    from hacknyang.config import Config
    from hacknyang.manager import Manager
    repo = demo_target.create(tmp_path / "target")
    (repo / "conf.txt").write_text("# -----BEGIN PRIVATE KEY-----\nverifyCertificates=True\nend\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "conf")
    (tmp_path / "targets.toml").write_text(f'[demo]\nrepo = "{repo}"\nprotected = ["tests/"]\ntest_cmd = ["true"]\n')
    m = Manager(cfg := Config(data=tmp_path / "d", targets_file=tmp_path / "targets.toml", policy_file=ROOT / "policy.toml"), Ledger(cfg.db))
    assert m.policies.bootstrap() is None
    eff = m.policies.effective("demo")
    with m.led.tx() as db:
        db.execute("INSERT INTO policy_snapshots(hash,version,body,created_at) VALUES(?,?,?,?)", (eff.hash, eff.version, json.dumps(eff.body), now()))
        db.execute("INSERT INTO tasks(id,target,prompt,live,state,base_commit,created_at,updated_at,policy_hash,policy_version) VALUES(?,?,?,?,?,?,?,?,?,?)",
                   ("t1", "demo", "x", 0, "running", gitops.head(repo), now(), now(), eff.hash, eff.version))
    gitops.add_worktree(repo, m.worktree("t1"), gitops.head(repo))
    return m


def test_names_and_context_cannot_hide_a_change(engine):
    """파일 이름에 든 토큰은 막고, 원래 있던 키 표시 때문에 최종 diff의 줄이 가려지면 그렇다고 말한다."""
    m, answers = engine, []

    class Worker:
        async def answer_approval(self, rid, verdict, reason, h):
            answers.append((rid, verdict))

    async def ask(rid, tool, **inp):
        job = asyncio.create_task(m._tool_approval("t1", "implement", 0, Worker(), {"request_id": rid, "tool": tool, "input": inp}, {}, {}))
        while not job.done() and not m.led.one("SELECT 1 FROM approvals WHERE id=?", rid):
            await asyncio.sleep(0.01)
        if not job.done():
            m.decide(rid, True)
        await job
    token = "AKIA" + "IOSFODNN7EXAMPLE"
    asyncio.run(ask("r1", "Write", file_path=f"src/{token}.txt", content="x\n"))
    asyncio.run(ask("r2", "Edit", file_path="conf.txt", old_string="verifyCertificates=True", new_string="verifyCertificates=False"))
    assert answers == [("r1", "deny"), ("r2", "allow")] and m.explain("demo", f"src/{token}.txt", "x")["rule"] == "SYS-SECRET"

    def finish_step(step, tree, **result):
        m._step_begin("t1", step, 0, tree=tree)
        m._step_done("t1", step, 0, {"tree": tree, **result})
    (m.worktree("t1") / "conf.txt").write_text("# -----BEGIN PRIVATE KEY-----\nverifyCertificates=False\nend\n")
    tree, changed = m._verified_tree("t1")
    finish_step("test", tree, passed=True, exit_code=0, mode="sandbox", output="ok", changed=changed)
    assert m.policy_step("t1", 0, tree)["passed"]
    for role in ("code_review", "req_review"):
        finish_step(role, tree, role=role, verdict="pass", findings=[], unverified=[], summary="")
    finish_step("judge", tree, policy_hash=m.policies.effective("demo").hash, route="approve", why="w", evidence="", unresolved=[], findings=[], used=0, limit=2)
    s = json.loads(m.led.one("SELECT summary FROM approvals WHERE id=?", m.prepare_final("t1", tree))["summary"])
    assert "verifyCertificates=False" not in s["diff"] and "가려져 보이지 않는 줄" in s["warnings"][0] and "git -C" in s["warnings"][0]


def test_binary_looking_text_is_still_shown(engine):
    """NUL 한 글자나 .gitattributes로 변경 내용을 숨기지 못한다."""
    from hacknyang import gitops
    m, wt = engine, engine.worktree("t1")
    (wt / "src/nul.sh").write_text("# x\n" * 1000 + "evil one\n\x00")
    (wt / ".gitattributes").write_text("*.cfg -diff\n")
    (wt / "a.cfg").write_text("evil two\n")
    tree = gitops.tree_hash(m.cfg.target("demo")["repo"], wt)
    shown = gitops.diff(m.cfg.target("demo")["repo"], m.led.task("t1")["base_commit"], tree)
    assert "+evil one" in shown and "+evil two" in shown and "Binary files" not in shown


def test_a_key_cut_by_the_output_limit_is_still_hidden(engine):
    """출력의 끝부분만 남길 때 키의 앞머리가 잘려 나가면 나머지가 키인 줄 모르게 된다. 자르기 전에 지운다."""
    key = "-----BEGIN PRIVATE KEY-----\\n" + ("A" * 64 + "\\n") * 700 + "-----END PRIVATE KEY-----\\n"
    task = engine.led.task("t1")
    code, out = asyncio.run(engine._sandboxed(task, git(engine.cfg.target("demo")["repo"], "rev-parse", "HEAD^{tree}"), ["printf", "%b", "x" * 100 + "\\n" + key * 2], "test"))
    assert code == 0 and "A" * 16 not in out and "[REDACTED]" in out


def test_malformed_token_counts_do_not_break_the_ledger(engine):
    m, task = engine, engine.led.task("t1")
    eff = m.policies.effective("demo")
    call, _ = m.budget.reserve(task, "design", 0, 1, "mock", eff.budget)
    m._usage(task, "design", call, {"cost_usd": 0.1, "source": "mock", "tokens": [1], "session_id": "s"}, eff)
    assert m.led.usage("t1")["tokens"] == {}


def test_secrets_never_reach_an_approval_or_a_result(server):
    """비밀값 형태의 내용은 지워서 보여 주고 승인받는 대신 쓰기를 거부한다."""
    server.stop()
    server.start(HN_FAKE_SCENARIO="secret")
    task = server.new_task()
    server.post(f"/approvals/{server.pending(task, 'tool')['id']}/deny", reason="선택 파일 제외")
    t = server.wait(task, lambda t: t["state"] in ("stopped", "failed") or t["pending_approvals"])
    denied = [e["data"] for e in server.events(task) if e["kind"] == "approval_auto_denied"]
    assert server.http.post("/policy/explain", json={"target": "demo", "path": "src/a.py", "text": PEM}).json()["rule"] == "SYS-SECRET", "미리 보기도 같은 판정이다"
    assert denied and denied[0]["rule"] == "SYS-SECRET" and t["state"] != "waiting_approval"


@pytest.mark.parametrize("value", [-1, float("nan"), float("inf"), "0.1", True, None])
def test_unusable_cost_is_unknown(value):
    from hacknyang.budget import reported
    assert reported(value) is None and reported(0.5) == 0.5


def test_moved_tag_is_not_covered_by_a_new_verification(server):
    task = done(server)
    move_branch(server, task)
    v = server.post(f"/tasks/{task}/verify", 201)["id"]
    server.post(f"/approvals/{server.pending(v, 'final')['id']}/approve")
    server.wait(v, "succeeded")
    assert server.get(f"/tasks/{task}/evidence")["verified_by"] == v
    git(server.repo, "tag", "-f", f"hn-{task}", "main")
    e = server.get(f"/tasks/{task}/evidence")
    assert e["verified_by"] is None and "태그" in e["items"][0]["note"] and not e["ready"]


@pytest.mark.parametrize("cost,sent,seen,state", [(0.1, 3, 3, "settled"), (0.0, 3, 3, "unknown"), (0.1, 4, 3, "unknown"), (0.0, 0, 0, "settled")])
def test_report_is_checked_against_relayed_requests(book, cost, sent, seen, state):
    """워커가 0원이라고 하거나 보고한 뒤에 요청이 더 나갔으면 미확인으로 두고 예약을 유지한다."""
    from types import SimpleNamespace

    from hacknyang.manager import Manager
    led, b = book
    call = reserve(book)[0]
    with led.tx() as db:
        db.execute("UPDATE calls SET session_id='s' WHERE id=?", (call,))
        b.settle(db, call, cost, "sdk", 1)
        led._event(db, "t1", "agent", "usage", {"call_id": call, "session_id": "s", "cost_usd": cost, "source": "sdk"}, "design")
    Manager._close_call(SimpleNamespace(led=led, budget=b), call, sent, seen)
    assert led.one("SELECT state FROM calls WHERE id=?", call)["state"] == state
    assert led.usage("t1")["cost_unknown"] == (state == "unknown") == bool(b.unknown("t1"))
