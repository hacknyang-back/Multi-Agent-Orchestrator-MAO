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
    p.until("document.querySelectorAll('.cats button').length === 19")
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
    p.until("document.querySelectorAll('.cats button').length === 19")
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


# ── 걷는 냥이 ── 위치는 화면이 실제로 쓰는 값(paint.where)을 그림 원본의 점으로 바꿔 읽는다. 화면에는 원본의 VIEW만 있다

WALKERS = ("prompt", "dock", "cube", "scout", "loupe", "aegis")


def watch(p):
    """20ms마다 여섯 냥이의 발 자리를 적어 둔다. P는 그림, AT(이름)은 [x, y], FAR(이름, 길목)은 거기까지의 거리."""
    p.js("""Promise.all([import('/office-walk-parts.js'), import('/office-parts.js')]).then(([{ WALK }, { PARTS }]) => {
      window.P = document.querySelector('.stage canvas').paint; window.NODE = WALK.node; window.VIEW = PARTS.view; window.TRACK = {};
      window.AT = (id) => { const u = document.querySelector('.stage canvas').clientWidth / VIEW[2], [x, , y] = P.where(id); return [x / u + VIEW[0], y / u + VIEW[1]]; };
      window.FAR = (id, n) => Math.hypot(AT(id)[0] - NODE[n][0], AT(id)[1] - NODE[n][1]);
      window.SEAT = Object.fromEntries(%s.map((id) => [id, AT(id).join()]));
      clearInterval(window.EYE); window.EYE = setInterval(() => { for (const id in SEAT) (TRACK[id] ??= []).push(AT(id)); }, 20);
    })""" % json.dumps(WALKERS))
    assert p.js("Object.keys(SEAT).length") == 6


def reaches(p, who, node, timeout=30):
    p.until(f"FAR('{who}', '{node}') < 6", timeout)


def sits(p, who, timeout=30):
    p.until(f"AT('{who}').join() === SEAT['{who}']", timeout)


def leap(p, who):
    """적어 둔 자리 사이에서 가장 크게 움직인 거리. 그림은 한 번에 0.2초 넘게 나아가지 않는다."""
    return p.js(f"TRACK['{who}'].reduce(([m, a], b) => [Math.max(m, a ? Math.hypot(b[0] - a[0], b[1] - a[1]) : 0), b], [0, null])[0]")


def visited(p, who, node):
    """지나갔는가. 한 장에 12씩, 한 장이 늦으면 16까지 걸으므로 길목을 똑바로 지나도 찍힌 점은 8까지 벌어진다. 여기서 가르는 갈림길(c와 d)은 111 떨어져 있다."""
    return p.js(f"TRACK['{who}'].some(([x, y]) => Math.hypot(x - NODE['{node}'][0], y - NODE['{node}'][1]) < 10)")


@needs_browser
def test_cats_fetch_an_orb_and_wait_at_my_desk(server, chromium):
    p = office(server, chromium)
    watch(p)
    task = server.new_task()
    reaches(p, "prompt", "neo")
    shot(p, "walk-neo")
    p.see("NOTES.md 파일을 써도 될까요?")  # 결정할 일은 냥이를 기다리지 않는다
    reaches(p, "prompt", "moon")
    time.sleep(1.5)
    assert p.js("FAR('prompt', 'moon')") < 6, "답을 받을 때까지 책상 앞에 있는다"
    shot(p, "walk-desk")
    server.post(f"/approvals/{server.pending(task)['id']}/deny", reason="x")
    server.post(f"/approvals/{server.pending(task)['id']}/approve")
    sits(p, "prompt", 60)
    reaches(p, "scout", "neo", 60)
    sits(p, "scout")
    finish(server, task)
    p.see("작업이 모두 끝났습니다", 90)
    for who in ("scout", "aegis", "loupe"):
        assert visited(p, who, "neo"), who
        sits(p, who)
    assert not any(visited(p, who, n) for who in ("dock", "cube") for n in ("neo", "moon")), "맡은 일이 없는 냥이는 걷지 않는다"
    assert max(leap(p, who) for who in WALKERS) < 140 and p.problems() == []
    # 다시 보기의 2배속에서도 모두 다녀온다
    p.js(f"location.hash = '#/office/{task}'")
    p.see("지난 기록을 다시 보여 줍니다")
    p.click("2배속")
    watch(p)
    p.see("여기까지가 이 작업의 기록입니다", 90)
    for who in ("prompt", "scout", "aegis", "loupe"):
        assert visited(p, who, "neo"), f"2배속의 {who}"
    assert p.problems() == []


@needs_browser
def test_a_cat_turns_around_on_the_way(server, chromium):
    """도중에 단계가 끝나거나 답을 받으면 있던 자리에서 돌아선다. 그림에 시키는 장면(acts)을 직접 넣어 때를 맞춘다."""
    p = office(server, chromium)
    watch(p)
    p.js("P.free(false)")  # 산책하는 냥이가 끼어들지 않게
    work = "['job', 'dock', 't:implement', { st: 'work', label: '구현', title: 'x' }]"
    p.js(f"P.act([{work}, ['stream', 'dock', 't:implement', 1]])")
    p.until("FAR('dock', 'c') < 40")
    p.js("P.act([['job', 'dock', 't:implement', null, true]])")
    sits(p, "dock")
    assert not visited(p, "dock", "cross"), "네오에게 가지 않고 돌아섰다"
    # 책상으로 가다가 답을 받으면 서류 없이 돌아선다. 네오 쪽에 있었으면 자리까지 되돌아가지 않고 갈림길에서 바로 책상으로 간다
    p.js(f"P.act([{work}, ['stream', 'dock', 't:implement', 1]])")
    reaches(p, "dock", "neo")
    p.js("TRACK.dock = []; P.act([['job', 'dock', 't:implement', { st: 'wait', label: '승인 요청', title: 'x' }], ['ask', 'r1', 'dock']])")
    p.until("FAR('dock', 'gap') < 40")
    p.js(f"P.act([{work}, ['answer', 'r1', true]])")
    assert visited(p, "dock", "d") and not visited(p, "dock", "c")
    sits(p, "dock")
    assert not visited(p, "dock", "moon") and leap(p, "dock") < 80
    # 잠깐 화면 밖으로 나갔다 와도 하던 심부름을 잊지 않는다
    p.js(f"P.act([{work}, ['stream', 'dock', 't:implement', 1]])")
    p.js("document.querySelector('.stage').style.marginTop = '-4000px'")
    p.until("!P.moving")
    p.js("document.querySelector('.stage').style.marginTop = ''")
    reaches(p, "dock", "neo")
    # 여럿이 기다리면 온 차례대로 다른 자리에 선다
    p.js("P.act(['prompt', 'cube', 'dock'].flatMap((id) => [['job', id, 'a:' + id, { st: 'wait', label: '승인 요청', title: 'x' }], ['ask', 'a' + id, id]]))")
    p.until("['prompt', 'cube', 'dock'].every((id) => ['moon', 'moon2', 'moon3'].some((n) => FAR(id, n) < 6))")
    assert p.js("new Set(['prompt', 'cube', 'dock'].map((id) => AT(id).map(Math.round).join())).size") == 3
    shot(p, "walk-three")
    assert p.problems() == []


def out(p):
    """지금 자리를 비운 냥이들"""
    return p.js("Object.keys(SEAT).filter((id) => AT(id).join() !== SEAT[id])")


@needs_browser
def test_cats_stroll_only_while_the_office_rests(server, chromium):
    """열린 작업이 없을 때만 책장에 다녀온다. 구슬도 말풍선도 없고, 목록에 산책이라고 적히며, 일이 들어오면 그친다."""
    p = office(server, chromium)
    watch(p)
    p.until("Object.keys(SEAT).some((id) => ['shelf', 'shelf2'].some((n) => FAR(id, n) < 6))", 60)
    assert p.js("[...document.querySelectorAll('.cats button')].filter(b => b.lastChild.textContent === '책장에 다녀오는 중').map(b => b.dataset.cat).sort().join()") == ",".join(sorted(out(p)))
    assert p.js("Object.keys(SEAT).every((id) => P.doing(id).st === 'rest')") and not any(visited(p, who, "neo") for who in WALKERS), "일하러 가는 자리에는 가지 않는다"
    shot(p, "stroll")
    walked = p.js("Object.keys(SEAT).filter((id) => P.strolling(id))")
    server.new_task()
    p.see("프롬프트가 승인을 기다립니다")
    reaches(p, "prompt", "moon")
    p.until("Object.keys(SEAT).every((id) => id === 'prompt' || AT(id).join() === SEAT[id])", 40)
    p.js("for (const id in TRACK) TRACK[id] = []")
    time.sleep(9)  # 쉴 때라면 적어도 한 마리는 나섰을 시간
    assert p.js("Object.entries(TRACK).every(([id, at]) => id === 'prompt' || at.every((x) => x.join() === SEAT[id]))"), "작업이 열려 있으면 걷는 냥이는 모두 일하는 중이다"
    assert walked and p.js("document.body.textContent.includes('책장에 다녀오는 중')") is False and p.problems() == []


@needs_browser
def test_pointing_at_a_cat_away_from_its_seat(server, chromium):
    p = office(server, chromium)
    watch(p)
    p.js("window.PAGE = ([x, y]) => { const r = document.querySelector('.stage canvas').getBoundingClientRect(), u = r.width / VIEW[2]; return [r.left + (x - VIEW[0]) * u, r.top + (y - VIEW[1]) * u]; }; 0")
    x0, y0 = p.js("PAGE([AT('prompt')[0], AT('prompt')[1] - 90])")
    server.new_task()
    reaches(p, "prompt", "moon")

    def point(x, y):
        p.cmd("Input.dispatchMouseEvent", type="mouseMoved", x=x, y=y)
    point(*p.js("PAGE([AT('prompt')[0], AT('prompt')[1] - 90])"))
    p.until("!document.querySelector('.tip').hidden && document.querySelector('.tip').textContent.includes('프롬프트')")
    assert "NOTES.md 쓰기 승인을 기다리는 중" in p.js("document.querySelector('.tip').textContent")
    point(x0, y0)
    p.until("document.querySelector('.tip').hidden")
    time.sleep(.3)
    assert p.js("document.querySelector('.tip').hidden"), "빈자리에는 아무도 없다"
    assert p.problems() == []


@needs_browser
def test_cats_are_in_place_without_walking(server, chromium):
    """다시 이은 화면, 처음 연 화면, 움직임 줄이기에서는 걷지 않고 있을 곳에 있다."""
    p = office(server, chromium)
    watch(p)
    task = server.new_task()
    p.until("FAR('prompt', 'cross') < 60")  # 걷는 도중에 끊는다
    server.kill9()
    p.see("연결 끊김")
    server.start()
    p.see("작업이 멈췄습니다")
    assert p.js("AT('prompt').join() === SEAT.prompt"), "멈춘 작업의 냥이는 자리에 앉아 있다"
    server.post(f"/tasks/{task}/resume")
    p.see("NOTES.md 파일을 써도 될까요?")
    reaches(p, "prompt", "moon")
    p.js("clearInterval(EYE); location.hash = '#/'")
    p.until("!document.querySelector('.office-page')")
    p.cmd("Emulation.setEmulatedMedia", features=[{"name": "prefers-reduced-motion", "value": "reduce"}])
    for calm in (True, False):
        p.cmd("Emulation.setEmulatedMedia", features=[{"name": "prefers-reduced-motion", "value": "reduce" if calm else ""}])
        p.js("location.hash = '#/office'")
        doing(p, "프롬프트", "쓰기 승인을 기다리는 중")
        p.js("window.P = document.querySelector('.stage canvas').paint; 0")
        assert p.js("FAR('prompt', 'moon')") < 6, "처음부터 책상 앞에 있다"
        if calm:
            still = "document.querySelector('.stage canvas').toDataURL()"
            a = p.js(still)
            time.sleep(1)
            assert p.js(still) == a, "움직임을 줄이면 그림이 멈춰 있다"
            shot(p, "walk-calm")
        p.js("location.hash = '#/'")
        p.until("!document.querySelector('.office-page')")
    assert p.problems() == []


@needs_browser
def test_walking_fits_a_phone(server, chromium):
    p = office(server, chromium, width=360, height=740)
    watch(p)
    server.new_task()
    for node in ("neo", "moon"):
        reaches(p, "prompt", node)
        p.js("[...document.querySelectorAll('.cats button')].find(b => b.textContent.includes('프롬프트')).click()")
        p.until("!document.querySelector('.tip').hidden")
        wide = p.js("[...document.querySelectorAll('body *')].filter(e => !e.closest('.pan')).filter(e => e.getBoundingClientRect().right > 361).map(e => e.tagName + '.' + e.className)")
        assert p.js("document.documentElement.scrollWidth") == 360 and wide == [], node
        p.until("(([t, q]) => t.left >= q.left && t.right <= q.right)(['.tip', '.pan'].map(c => document.querySelector(c).getBoundingClientRect()))", 5)  # 설명이 잘리지 않는다
        shot(p, f"walk-phone-{node}")
    assert p.problems() == []


def test_office_files(server):
    folder = ROOT / "hacknyang/web/office"
    for f in folder.iterdir():
        r = server.http.get(f"/{f.name}")
        assert r.status_code == (404 if f.suffix == ".txt" else 200) and (r.status_code == 404 or r.content == f.read_bytes()), f.name
        assert server.http.get(f"/office/{f.name}").status_code == 404
    kinds_ = {n: server.http.get(f"/{n}").headers["content-type"].split(";")[0] for n in ("office.js", "office.css", "office-1600.webp", "office-jua.woff2")}
    assert kinds_["office.js"] in ("text/javascript", "application/javascript") and kinds_["office.css"] == "text/css" and kinds_["office-1600.webp"] == "image/webp" and kinds_["office-jua.woff2"] == "font/woff2"
    assert "OPEN FONT LICENSE" in (folder / "office-jua.LICENSE.txt").read_text().upper()
    assert sum(f.stat().st_size for f in folder.iterdir() if "1600" not in f.name) < 1_900_000, "큰 화면에서 받는 크기"
