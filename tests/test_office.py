"""고양이 사무실: 엔진이 남기는 기록, 모든 작업의 소식(/events), 그리고 실제 Chromium으로 보는 움직임. 공급자 호출 0회."""
import json
import os
import socket
import time

import pytest
from websockets.exceptions import InvalidStatus
from websockets.sync.client import connect

from conftest import ROOT, TASK
from stub_api import claude_limit
from test_recovery import finish
from test_remote import done
from test_web import OVERFLOW, chromium, link, needs_browser, session, web_origin  # noqa: F401
from test_workers import edit, kinds, needs_codex, plan, start  # noqa: F401

from hacknyang.feed import FIELDS


def listen(server, **headers):
    return connect(f"ws://127.0.0.1:{server.port}/events", additional_headers=headers or {"Authorization": server.http.headers["Authorization"]}, max_size=None)


def hear(ws, until, timeout=40):
    """until(소식)이 참이 될 때까지 받은 소식 전부."""
    got, end = [], time.time() + timeout
    while not got or not until(got[-1]):
        got.append(json.loads(ws.recv(timeout=max(.1, end - time.time()))))
    return got


def steps(server, task, kind):
    return [(e["step"], e["data"].get("decision") or e["data"].get("reason") or e["data"].get("why")) for e in server.events(task) if e["kind"] == kind]


# ── 엔진의 기록 ──

def test_records_name_the_step(server):
    """승인의 답과 무효에도 어느 단계의 일인지 남는다."""
    task = server.new_task()
    server.post(f"/approvals/{server.pending(task)['id']}/deny", reason="x")
    server.pending(task)
    server.post(f"/tasks/{task}/pause")
    server.wait(task, "stopped")
    assert steps(server, task, "approval_decided") == [("implement", "denied")]
    assert [s for s, _ in steps(server, task, "approval_void")] == ["implement"]


@pytest.mark.server(scenario="limit_unknown")
def test_clearing_a_limit_is_recorded_once(server):
    task = server.new_task()
    server.wait(task, "stopped")
    assert kinds(server, task, "usage_limit_cleared") == []
    server.post(f"/tasks/{task}/resume")
    server.to_final(task)
    assert kinds(server, task, "usage_limit_cleared") == [{"worker": "mock", "why": "user"}], "지운 것이 없으면 기록도 없다"


def test_an_answer_clears_the_limit(plan):
    edit(plan, 'on_limit = "switch"', 'on_limit = "wait"')
    plan.claude.faults = [claude_limit(time.time() + 2)]
    task = start(plan, "claude")
    plan.pending(task, "tool")
    assert [d["why"] for d in kinds(plan, task, "usage_limit_cleared")] == ["answered"]


# ── 소식 ──

def test_feed_needs_the_same_login(server):
    c = session(server)
    cookie, good = c.headers["Cookie"], web_origin(server)

    def open_(**headers):
        return connect(f"{good.replace('http', 'ws')}/events", sock=socket.create_connection(("127.0.0.1", server.port)), additional_headers=headers)
    with open_(Cookie=cookie, Origin=good) as ws:
        first = json.loads(ws.recv(timeout=10))
        assert first["start"] and (first["tasks"], first["asks"], first["events"]) == ([], [], [])
    for headers in ({}, {"Cookie": cookie}, {"Cookie": cookie, "Origin": "http://evil.example"}, {"Origin": good}):
        with pytest.raises(InvalidStatus) as e:
            open_(**headers)
        assert e.value.response.status_code == 403, headers


def test_feed_follows_every_task(server):
    """두 작업의 기록이 빠짐없이, 한 번씩, 정해 둔 항목만 온다. 다시 이으면 처음부터 온다."""
    with listen(server) as ws:
        hear(ws, lambda m: m["start"])
        one = server.new_task()
        got = hear(ws, lambda m: m["asks"])
        assert [(a["task_id"], a["kind"], a["subject"]) for a in got[-1]["asks"]] == [(one, "tool", "NOTES.md")]
        two = server.new_task()  # 앞 작업 다음 차례를 기다린다
        got += hear(ws, lambda m: len(m["tasks"]) == 2)
        server.post(f"/approvals/{server.pending(one)['id']}/deny", reason="MARK-REASON")
        server.post(f"/approvals/{server.pending(one)['id']}/approve")
        server.post(f"/approvals/{server.pending(one, 'final')['id']}/approve")
        # 확정할 차례와 두 번째 작업의 차례 가운데 어느 쪽이 먼저인지는 정해져 있지 않다. 두 번째를 취소하면 첫 번째가 끝난다
        got += hear(ws, lambda m: any(a["task_id"] == two for a in m["asks"]))
        server.post(f"/tasks/{two}/cancel")
        got += hear(ws, lambda m: {(t["id"], t["state"]) for t in m["tasks"]} == {(one, "succeeded"), (two, "cancelled")})
        with pytest.raises(TimeoutError):
            ws.recv(timeout=1.5)  # 달라진 것이 없으면 조용하다
    assert not any(m["start"] for m in got)
    assert [t["order"] for t in sorted(got[-1]["tasks"], key=lambda t: t["order"])] == [0, 1]
    for task in (one, two):
        want = [(e["seq"], e["kind"], e["step"]) for e in server.events(task) if e["kind"] in FIELDS]
        assert [(e["seq"], e["kind"], e["step"]) for m in got for e in m["events"] if e["task_id"] == task] == want
    raw = json.dumps(got, ensure_ascii=False)
    assert all(set(e["data"]) <= set(FIELDS[e["kind"]]) for m in got for e in m["events"])
    assert "MARK-REASON" not in raw and "def slugify" not in raw, "거절한 까닭, 파일 내용은 보내지 않는다"
    server.kill9()
    server.start()
    with listen(server) as ws:
        again = json.loads(ws.recv(timeout=10))
    assert again["start"] and {t["id"] for t in again["tasks"]} == {one, two}
    seen = [(e["seq"], e["kind"]) for e in again["events"] if e["task_id"] == one]
    assert seen == sorted(seen) and sum(k == "tool_request" for _, k in seen) == 1 and seen[0][0] == 1
    for t in again["tasks"]:
        assert server.get(f"/tasks/{t['id']}")["order"] == t["order"], "다시 보기에서도 같은 냥이가 맡는다"


@pytest.mark.server(HN_REMOTE_SCENARIO="passed")
def test_feed_carries_remote_builds_of_finished_tasks(server):
    with listen(server) as ws:
        task = done(server)
        r = server.post(f"/tasks/{task}/remote", 201, profile="dotnet-console")
        got = hear(ws, lambda m: m["asks"] and m["asks"][0]["kind"] == "remote_planned")
        server.post(f"/remote/{r['id']}/approve")
        got += hear(ws, lambda m: any(e["kind"] == "remote_state" and e["data"]["to"] == "passed" for e in m["events"]))
    moves = [e["data"]["to"] for m in got for e in m["events"] if e["kind"] == "remote_state"]
    assert moves == ["checking", "sending", "running", "collecting", "passed"]


# ── 화면 ──

STAGE = "[...document.querySelectorAll('.stages li')].map(li => li.className)"


def shot(p, name):
    if out := os.environ.get("HN_SHOT_DIR"):
        p.shot(f"{out}/{name}.png")


def office(server, chromium, **size):
    p = chromium.page(link(server), **size)
    p.see("프로젝트")
    assert p.js("performance.getEntriesByType('resource').filter(r => r.name.includes('/office')).length") == 0, "열지 않으면 받지 않는다"
    p.js("document.querySelector('a.go').click()")
    p.see("지금은 모두 쉬고 있습니다")
    p.until("document.querySelectorAll('.cats button').length === 16")
    return p


def cat(p, name):
    """냥이 목록에 적힌 지금 하는 일."""
    return p.js(f"[...document.querySelectorAll('.cats button')].find(b => b.querySelector('strong').textContent === {json.dumps(name)}).lastChild.textContent")


def doing(p, name, text, timeout=30):
    p.until(f"[...document.querySelectorAll('.cats button')].find(b => b.querySelector('strong').textContent === {json.dumps(name)}).lastChild.textContent.includes({json.dumps(text)})", timeout)


@needs_browser
def test_office_moves_with_the_real_ledger_and_takes_decisions(server, chromium):
    p = office(server, chromium)
    task = server.new_task()
    p.see("아틀라스가 새 요청을 받았습니다")
    p.see("프롬프트가 승인을 기다립니다")
    p.see("프롬프트가 NOTES.md 파일을 써도 되는지 묻습니다")
    doing(p, "프롬프트", "NOTES.md 쓰기 승인을 기다리는 중")
    assert p.js("document.title").startswith("(1) 고양이 사무실") and cat(p, "네오") == "책 읽는 중"
    shot(p, "office-asking")
    p.click("보고 결정하기")
    p.see("파일 쓰기를 승인할까요?")
    p.type("#reason", "선택 파일 제외")
    p.click("거절")
    p.until("!document.querySelector('dialog').open")
    p.see("src/textkit/slugify.py 파일을 써도 될까요?")
    p.click("보고 결정하기")
    p.see("def slugify")
    p.click("승인")
    p.see("결과를 확정할까요?")
    p.click("보고 결정하기")
    p.see("이 결과를 확정할까요?")
    p.click("승인")
    p.see("작업이 모두 끝났습니다")
    assert set(p.js(STAGE)) == {"done"} and "지금은 모두 쉬고 있습니다" in p.text()
    assert cat(p, "프롬프트") == "일을 기다리는 중", "기록에 없는 일을 하지 않는다"
    server.wait(task, "succeeded")
    assert [len(x) for x in server.refs(task)] == [1, 1]
    # 두 번째 작업은 다음 냥이가 맡고, 작업 화면으로 나가면 사무실의 모습이 남지 않는다
    server.new_task()
    doing(p, "독", "승인을 기다리는 중")
    p.js("[...document.querySelectorAll('.side a')].find(a => a.textContent === '작업 화면 열기').click()")
    p.see("파일 쓰기를 승인할까요?")
    assert p.js("document.body.className") == "" and p.js("document.querySelectorAll('.office-page').length") == 0
    assert p.problems() == []


@needs_browser
def test_office_survives_a_lost_connection(server, chromium):
    p = office(server, chromium)
    task = server.new_task()
    p.see("프롬프트가 NOTES.md 파일을 써도 되는지 묻습니다")
    server.kill9()
    p.see("연결 끊김")
    server.start()
    p.see("실시간 연결됨")
    p.see("작업이 멈췄습니다")
    assert p.js("document.querySelector('.asking .decide').textContent") == "작업 화면에서 보기"
    doing(p, "프롬프트", "작업이 멈춰 쉬는 중")
    server.post(f"/tasks/{task}/resume")
    p.see("멈췄던 작업을 다시 시작합니다")
    p.see("NOTES.md 파일을 써도 될까요?")
    assert p.problems() == []


@needs_browser
@pytest.mark.server(scenario="rework")
def test_office_shows_a_failed_test_and_replays_it(server, chromium):
    p = office(server, chromium)
    task = server.new_task()
    server.post(f"/approvals/{server.pending(task)['id']}/deny", reason="x")
    server.post(f"/approvals/{server.pending(task)['id']}/approve")
    p.see("시험이 실패했습니다")
    doing(p, "프롬프트", "고칠 곳을 기다리는 중")
    assert p.js(STAGE)[2] == "bad"
    shot(p, "office-stuck")
    server.post(f"/approvals/{server.pending(task, 'tool')['id']}/approve")
    p.see("프롬프트가 고쳐서 다시 만듭니다(1번째)")
    p.see("시험을 모두 통과했습니다")
    finish(server, task)
    p.see("작업이 모두 끝났습니다", 60)
    p.see("지난 작업 다시 보기")
    p.js(f"location.hash = '#/office/{task}'")
    p.see("지난 기록을 다시 보여 줍니다. 지금 일어나는 일이 아닙니다.")
    p.click("2배속")
    p.see("시험이 실패했습니다", 60)
    p.see("여기까지가 이 작업의 기록입니다", 60)
    assert set(p.js(STAGE)) == {"done"} and p.js("document.querySelectorAll('.asking:not([hidden])').length") == 0, "지난 일에 결정 단추를 두지 않는다"
    assert p.problems() == []


@needs_browser
@needs_codex
def test_office_shows_a_limit_and_the_handover(plan, chromium):
    plan.claude.faults = [None, None, None, claude_limit(time.time() + 3600)]
    p = office(plan, chromium)
    task = start(plan, "claude")
    plan.post(f"/approvals/{plan.pending(task)['id']}/deny", reason="x")
    p.see("한도에 걸렸습니다", 60)
    doing(p, "프롬프트", "구독 한도에 걸려 쉬는 중")
    p.see("레스큐가 ChatGPT 구독(Codex)로 이어받습니다")
    doing(p, "레스큐", "쓰기 승인을 기다리는 중")
    time.sleep(1.5)
    shot(p, "office-handover")
    assert "레스큐" in p.js("document.querySelectorAll('.stages li')[1].textContent") and p.problems() == []


@needs_browser
def test_office_on_a_phone(server, chromium):
    p = office(server, chromium, width=360, height=740)
    p.js("document.querySelectorAll('details').forEach(d => { d.open = true; })")
    server.new_task()
    p.see("프롬프트가 NOTES.md 파일을 써도 되는지 묻습니다")
    wide = p.js("[...document.querySelectorAll('body *')].filter(e => !e.closest('.pan')).filter(e => e.getBoundingClientRect().right > 361).map(e => e.tagName + '.' + e.className)")
    assert p.js("document.documentElement.scrollWidth") == 360 and wide == []
    assert p.js("[...document.querySelectorAll('button, summary, .decide')].filter(b => b.offsetParent && b.getBoundingClientRect().height < 44).map(b => b.textContent)") == []
    shot(p, "office-phone")
    p.click("보고 결정하기")
    p.see("파일 쓰기를 승인할까요?")
    assert p.js("document.querySelector('dialog').getBoundingClientRect().right <= 360")
    p.click("닫기")
    server.kill9()
    p.see("연결 끊김")
    assert p.js("document.documentElement.scrollWidth") == 360 and p.problems() == []


@needs_browser
def test_office_respects_reduced_motion_and_points_at_cats(server, chromium):
    p = chromium.page()
    p.cmd("Emulation.setEmulatedMedia", features=[{"name": "prefers-reduced-motion", "value": "reduce"}])
    p.goto(link(server))
    p.see("프로젝트")
    p.js("document.querySelector('a.go').click()")
    p.until("document.querySelectorAll('.cats button').length === 16")
    p.see("지금은 모두 쉬고 있습니다")
    assert p.js("[...document.querySelectorAll('.tools button')][0].getAttribute('aria-pressed')") == "true"
    server.new_task()
    doing(p, "프롬프트", "쓰기 승인을 기다리는 중")
    still = "document.querySelector('.stage canvas').toDataURL().length + ':' + document.querySelector('.stage canvas').toDataURL().slice(-4000)"
    time.sleep(1)
    a = p.js(still)
    time.sleep(1)
    assert p.js(still) == a, "움직임을 줄이면 그림이 멈춰 있다"
    p.js("[...document.querySelectorAll('.cats button')].find(b => b.textContent.includes('스카우트')).click()")
    p.until("!document.querySelector('.tip').hidden && document.querySelector('.tip').textContent.includes('스카우트')")
    x, y = p.js("(() => { const r = document.querySelector('.stage canvas').getBoundingClientRect(); return [r.left + 4, r.top + 4]; })()")
    p.cmd("Input.dispatchMouseEvent", type="mouseMoved", x=x, y=y)
    p.until("document.querySelector('.tip').hidden")
    assert p.problems() == []


def test_office_files(server):
    folder = ROOT / "hacknyang/web/office"
    for f in folder.iterdir():
        r = server.http.get(f"/{f.name}")
        assert r.status_code == (404 if f.suffix == ".txt" else 200) and (r.status_code == 404 or r.content == f.read_bytes()), f.name
        assert server.http.get(f"/office/{f.name}").status_code == 404
    kinds_ = {n: server.http.get(f"/{n}").headers["content-type"].split(";")[0] for n in ("office.js", "office.css", "office-1400.webp", "office-jua.woff2")}
    assert kinds_["office.js"] in ("text/javascript", "application/javascript") and kinds_["office.css"] == "text/css" and kinds_["office-1400.webp"] == "image/webp" and kinds_["office-jua.woff2"] == "font/woff2"
    assert "OPEN FONT LICENSE" in (folder / "office-jua.LICENSE.txt").read_text().upper()
    assert sum(f.stat().st_size for f in folder.iterdir() if "1400" not in f.name) < 1_900_000, "큰 화면에서 받는 크기"
