"""웹: 인증 경계(HTTP 수준)와 실제 Chromium으로 하는 사용자 흐름. 모두 Fake 워커(유료 호출 0회)."""
import hashlib
import http.server
import json
import os
import socket
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest
from websockets.exceptions import InvalidStatus
from websockets.sync.client import connect

import browser as br
from conftest import ROOT, TASK, free_port
from hacknyang import webauth
from test_recovery import count, finish

needs_browser = pytest.mark.skipif(not br.find(), reason="Chromium이 없어 브라우저 시험을 건너뜀(미검증)")


def hnctl(server, *args):
    return subprocess.run([".venv/bin/hnctl", *args], capture_output=True, text=True, cwd=ROOT, env=server.env)


def link(server, *args):
    return hnctl(server, "web", *args).stdout.split()[-1]


def web_origin(server):
    return server.post("/web/links", 201)["url"].rstrip("/")


def session(server):
    """일회성 코드로 세션을 얻은 '브라우저'(쿠키 + 같은 출처 헤더)."""
    origin = web_origin(server)
    c = httpx.Client(base_url=f"http://127.0.0.1:{server.port}", timeout=30, headers={
        "Host": origin.removeprefix("http://"), "Origin": origin, "X-HN-Web": "1"})
    r = c.post("/web/session", json={"code": server.post("/web/links", 201)["code"]})
    assert r.status_code == 204, r.text
    raw = r.headers["set-cookie"]
    assert "HttpOnly" in raw and "SameSite=strict" in raw and "Domain" not in raw
    c.headers["Cookie"] = raw.split(";")[0]
    return c


def test_one_time_code_and_session_rules(server):
    c = session(server)
    body = {"target": "demo", "task": TASK}
    assert c.get("/targets").status_code == 200
    # 쿠키만으로는 변경할 수 없다: 출처와 전용 헤더가 모두 맞아야 한다
    for drop in ({"Origin": "http://evil.example"}, {"Origin": f"http://127.0.0.1:{server.port}"}, {"Origin": "null"}):
        assert c.post("/tasks", json=body, headers=drop).status_code == 403, drop
    for name in ("Origin", "X-HN-Web"):
        bare = httpx.Client(base_url=c.base_url, headers={k: v for k, v in c.headers.items() if k.lower() != name.lower()})
        assert bare.post("/tasks", json=body).status_code == 403, name
    assert c.get("/targets").json()["targets"][0]["states"] == {}, "거부된 요청은 작업을 만들지 않는다"
    assert c.post("/web/links").status_code == 401, "브라우저 세션으로 새 연결 링크를 만들 수 없다"
    # 코드는 한 번만, 우리 출처에서만
    code = server.post("/web/links", 201)["code"]
    assert c.post("/web/session", json={"code": code}, headers={"Origin": "http://evil.example"}).status_code == 401
    assert c.post("/web/session", json={"code": code}).status_code == 204, "다른 출처의 시도가 코드를 소모하지 않는다"
    assert c.post("/web/session", json={"code": code}).status_code == 401
    # 위조 쿠키, 다른 호스트 이름(DNS 리바인딩)
    good = c.headers["Cookie"]
    for bad in (good[:-1] + ("0" if good[-1] != "0" else "1"), "hn_session=9999999999.x." + "0" * 64, "hn_session=", "hn_session=."):
        assert c.get("/targets", headers={"Cookie": bad}).status_code == 401, bad
    assert c.get("/targets", headers={"Host": "evil.example"}).status_code == 421
    # 인증하지 않은 요청은 쿠키가 묶인 웹 호스트 이름을 알아낼 수 없다
    name = c.headers["Host"].split(":")[0]
    for host in (f"127.0.0.1:{server.port}", f"localhost:{server.port}", "evil.example"):
        for path in ("/", "/app.js", "/hn-tokens.css", "/crest.png", "/targets", "/board", "/none"):
            r = httpx.get(f"http://127.0.0.1:{server.port}{path}", headers={"Host": host})
            assert name not in r.text + str(r.headers), (host, path)
    token = (server.data / "token").read_text().strip()
    assert token not in good and token not in c.get("/").text + c.get("/app.js").text


def test_session_and_code_expire(monkeypatch):
    web = webauth.WebAuth("t" * 64, 1)
    cookie = web.redeem(web.issue_code())
    assert 0 < web.session_left(cookie) <= webauth.SESSION_TTL
    assert webauth.WebAuth("u" * 64, 1).session_left(cookie) == 0, "토큰을 바꾸면 기존 세션이 모두 끊긴다"
    code, real, mono = web.issue_code(), time.time(), time.monotonic()
    monkeypatch.setattr(webauth.time, "time", lambda: real + webauth.SESSION_TTL + 1)
    monkeypatch.setattr(webauth.time, "monotonic", lambda: mono + webauth.CODE_TTL + 1)
    assert web.session_left(cookie) == 0 and web.redeem(code) is None


def test_websocket_needs_same_origin_session(server):
    task, c = server.new_task(), session(server)
    cookie, good = c.headers["Cookie"], web_origin(server)
    url = f"{good.replace('http', 'ws')}/tasks/{task}/events"

    def open_(**headers):
        # 이름 풀이에 기대지 않고 루프백에 직접 연결한다
        return connect(url, sock=socket.create_connection(("127.0.0.1", server.port)), additional_headers=headers)
    with open_(Cookie=cookie, Origin=good) as ws:
        assert json.loads(ws.recv(timeout=10))["seq"] == 1
    for headers in ({"Cookie": cookie}, {"Cookie": cookie, "Origin": "http://evil.example"}, {"Origin": good},
                    {"Cookie": cookie, "Origin": f"http://127.0.0.1:{server.port}"}):
        with pytest.raises(InvalidStatus) as e:
            open_(**headers)
        assert e.value.response.status_code == 403, headers


def test_start_is_idempotent_per_key(server):
    body = {"target": "demo", "task": TASK}
    with ThreadPoolExecutor(5) as pool:
        got = list(pool.map(lambda _: server.http.post("/tasks", json=body, headers={"Idempotency-Key": "same-key-1"}), range(5)))
    assert {r.status_code for r in got} == {201} and len({r.json()["id"] for r in got}) == 1
    assert len(server.get("/tasks", target="demo")) == 1
    r = server.http.post("/tasks", json={**body, "task": "다른 요청"}, headers={"Idempotency-Key": "same-key-1"})
    assert r.status_code == 409


def test_shared_tokens_are_unmodified_and_only_listed_files_are_served(server):
    web = ROOT / "hacknyang/web"
    css = (web / "sf/hn-tokens.css").read_bytes()
    assert hashlib.sha256(css).hexdigest() in (web / "sf/SOURCE.txt").read_text(), "공통 토큰은 고치지 않고 style.css에서만 바꾼다"
    assert server.http.get("/hn-tokens.css").content == css and server.http.get("/crest.png").headers["content-type"] == "image/png"
    for path in ("/index.html", "/SOURCE.txt", "/sf/SOURCE.txt", "/token", "/..%2fapi.py", "/MAO.png"):
        assert server.http.get(path).status_code == 404, path
    # 첫 접속에 받는 것 전부의 크기 예산(글꼴·원본 그림을 실수로 넣으면 걸린다)
    assert sum((web / f).stat().st_size for f in ("index.html", "app.js", "style.css", "sf/hn-tokens.css", "archon.webp", "crest.png")) < 120_000


def test_board_lists_what_needs_a_person(server):
    """첫 화면과 hnctl board가 같은 자료를 본다. 결정할 일이 없어지면 목록에서도 사라진다."""
    asks = lambda: [(t["id"], a["kind"], a.get("subject")) for t in server.get("/board")["open"] for a in t["asks"]]  # noqa: E731
    assert httpx.get(f"http://127.0.0.1:{server.port}/board").status_code == 401
    assert server.get("/board") == {"open": [], "recent": []} and "결정할 일 0건" in hnctl(server, "board").stdout
    task = server.new_task()
    a = server.pending(task)
    waiting = server.new_task()  # 한 번에 하나씩 돈다: 두 번째는 차례를 기다릴 뿐 결정할 일이 아니다
    assert asks() == [(task, "tool", a["subject"])]
    out = hnctl(server, "board").stdout
    assert "결정할 일 1건" in out and f"파일 쓰기 승인: {a['subject']}" in out and waiting in out.split("진행 중")[1]
    server.post(f"/tasks/{task}/pause")
    assert (task, "stopped", None) in asks() and len([x for x in asks() if x[0] == task]) == 1, "무효가 된 승인은 세지 않는다"
    server.post(f"/tasks/{waiting}/cancel")
    server.post(f"/tasks/{task}/resume")
    server.to_final(task)
    assert asks() == [(task, "final", None)]
    finish(server, task)
    b = server.get("/board")
    assert b["open"] == [] and [t["id"] for t in b["recent"]] == [task, waiting]
    r = server.post(f"/tasks/{task}/remote", 201, profile="dotnet-console")
    assert asks() == [(task, "remote_planned", None)] and "원격 빌드 승인" in hnctl(server, "board").stdout
    server.post(f"/remote/{r['id']}/cancel")
    assert asks() == []
    late = server.post("/tasks", 201, target="demo", task="\n 둘째 줄부터 적은 요청")["id"]
    assert next(t["prompt"] for t in server.get("/board")["open"] if t["id"] == late) == "둘째 줄부터 적은 요청"


def test_cli_does_not_send_token_to_an_impostor(server):
    seen, relay = [], {"on": None, "used": False}

    class Impostor(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(dict(self.headers))
            self.send_response(200)
            self.end_headers()
            answer = b'{"proof": "0000"}'
            if relay["on"]:
                answer, relay["used"] = httpx.get(f"http://127.0.0.1:{relay['on']}{self.path}").content, True
            self.wfile.write(answer)

        def log_message(self, *a):
            pass
    fake = http.server.HTTPServer(("127.0.0.1", free_port()), Impostor)
    threading.Thread(target=fake.serve_forever, daemon=True).start()
    real = server.port
    server.env["HN_PORT"] = str(fake.server_port)
    p = hnctl(server, "status", "x")
    assert p.returncode == 1 and "서버가 아닙니다" in p.stderr
    # 가짜 서버가 진짜 서버에 물어 답을 그대로 전달해도 통하지 않는다(증명이 포트에 묶여 있다)
    relay["on"] = real
    p = hnctl(server, "status", "x")
    fake.shutdown()
    assert p.returncode == 1 and "서버가 아닙니다" in p.stderr and relay["used"]
    assert seen and not any("authorization" in {k.lower() for k in h} for h in seen)


# ── 실제 브라우저 ──

@pytest.fixture
def chromium():
    b = br.Browser()
    yield b
    b.close()


SEQS = "[...document.querySelectorAll('#log .n')].map(n => +n.textContent)"
# 문서보다 넓어진 요소(스크롤 상자 안쪽은 제외)
OVERFLOW = """[...document.querySelectorAll('body *')].filter(e => !e.closest('pre') || e.tagName === 'PRE')
  .filter(e => e.getBoundingClientRect().right > WIDTH + 1).map(e => e.tagName + '.' + e.className)"""


@needs_browser
def test_cli_and_browser_share_one_run_through_a_crash(server, chromium):
    """CLI로 시작 → 웹에서 확인·중단·재개 → 서버 강제 종료 → 자동 재연결 → 웹에서 확정 → CLI에서 확인."""
    task = hnctl(server, "start", "--target", "demo", "--task", '<img src=x onerror="window.hacked=1"> slugify를 추가하라') \
        .stdout.split("작업 ID     : ")[1].split()[0]
    url = link(server, task)
    p = chromium.page(url)
    p.see("파일 쓰기를 승인할까요?")
    assert p.js("location.hash") == f"#/t/{task}" and "code" not in p.js("location.href")
    assert p.js("document.cookie") == "" and p.js("localStorage.length + sessionStorage.length") == 0
    assert p.js("[window.hacked ?? 0, document.querySelectorAll('main img').length]") == [0, 0], "입력은 글자로만 보인다"

    p.click("멈춤")
    p.see("직접 멈췄습니다")
    assert "user_pause" in hnctl(server, "status", task).stdout
    p.click("재개")
    p.see("파일 쓰기를 승인할까요?")
    assert "도구 승인 — NOTES.md" in hnctl(server, "status", task).stdout
    assert p.js(f"!({p.button('거절')})"), "사유 없이 거절할 수 없다"
    p.type("#reason", "선택 파일 제외")
    p.click("거절")
    p.see("src/textkit/slugify.py 파일에")

    server.kill9()
    p.see("연결 끊김")
    server.start()
    p.see("서버가 다시 시작되어 멈췄습니다")
    p.see("실시간 연결됨")
    p.click("재개")
    p.see("src/textkit/slugify.py 파일에")
    p.click("승인")
    p.see("이 결과를 확정할까요?")
    p.goto("about:blank")                          # 창을 닫았다가
    p.until("location.href === 'about:blank'")
    p.goto(f"{web_origin(server)}/#/t/{task}")  # 새로 연다: 세션은 남아 있고 기록은 처음부터 복원된다
    p.see("이 결과를 확정할까요?")
    p.click("승인")
    p.see("확정된 결과")
    p.until("document.querySelector('#link').textContent === ''")  # 서버가 끝난 작업의 스트림을 닫았다

    ledger = [e["seq"] for e in server.events(task)]
    assert p.js(SEQS) == ledger == list(range(1, len(ledger) + 1)), "끊김·재시작·새로고침 뒤에도 누락·중복 없음"
    commits, tags = server.refs(task)
    assert len(commits) == 1 and len(tags) == 1 and "succeeded" in hnctl(server, "status", task).stdout
    assert p.problems() == []
    q = chromium.page(url)                          # 이미 쓴 링크
    q.see("이미 썼거나 만료된 링크입니다")


@needs_browser
def test_reconnect_without_reload_has_no_gaps(server, chromium):
    """같은 화면을 둔 채 연결만 끊었다 붙인다. 화면에 쌓인 기록에 누락·중복이 없어야 한다."""
    task = server.new_task()
    p = chromium.page(link(server, task))
    p.see("실시간 연결됨")
    p.cmd("Network.emulateNetworkConditions", offline=True, latency=0, downloadThroughput=-1, uploadThroughput=-1)
    server.kill9()                                  # 열린 WebSocket도 확실히 끊는다
    p.see("연결 끊김")
    server.start()
    server.post(f"/tasks/{task}/resume")
    final = server.to_final(task)                   # 화면이 끊긴 사이 이벤트가 쌓인다
    p.cmd("Network.emulateNetworkConditions", offline=False, latency=0, downloadThroughput=-1, uploadThroughput=-1)
    p.see("이 결과를 확정할까요?")
    server.post(f"/approvals/{final['id']}/approve")
    server.wait(task, "succeeded")  # 커밋 뒤 태그·완료 이벤트까지 기록된 다음에 비교한다
    ledger = [e["seq"] for e in server.events(task)]
    p.until(f"{SEQS}.length === {len(ledger)}")
    assert p.js(SEQS) == ledger


@needs_browser
def test_two_windows_decide_once(server, chromium):
    task = server.new_task()
    one, two = chromium.page(link(server, task)), None
    one.see("파일 쓰기를 승인할까요?")
    two = chromium.page(f"{web_origin(server)}/#/t/{task}")
    two.see("파일 쓰기를 승인할까요?")
    # 두 창에서 같은 요청에 거의 동시에 응답: 응답이 화면에 반영되기 전에 둘 다 보낸다
    rid = server.pending(task)["id"]
    send = f"""Promise.all([1, 2, 3].map(() => fetch('/approvals/{rid}/approve', {{method: 'POST', headers: {{'X-HN-Web': '1'}}}})
               .then(r => r.json()).then(b => b.duplicate)))"""
    results = one.js(send) + two.js(send)
    assert results.count(False) == 1 and results.count(True) == 5
    two.see("src/textkit/slugify.py 파일에")
    server.post(f"/approvals/{server.pending(task)['id']}/approve")
    final = server.pending(task, "final")
    one.see("이 결과를 확정할까요?")
    two.see("이 결과를 확정할까요?")
    one.js(f"{one.button('승인')}.click()")
    two.js(f"({two.button('승인')})?.click()")
    one.see("확정된 결과")
    two.see("확정된 결과")
    ev = server.events(task)
    assert sum(e["kind"] == "approval_decided" and e["data"]["request_id"] == final["id"] for e in ev) == 1
    assert [len(x) for x in server.refs(task)] == [1, 1]


@needs_browser
@pytest.mark.server(scenario="review_conflict")
def test_narrow_screen_shows_evidence_and_buttons(server, chromium):
    task = server.new_task()
    p = chromium.page(link(server, task), width=360, height=740)
    p.see("파일 쓰기를 승인할까요?")
    p.type("#reason", "선택 파일 제외")
    p.click("거절")
    p.see("src/textkit/slugify.py 파일에")
    p.click("승인")
    p.see("이 결과를 확정할까요?")
    for evidence in ("두 검토의 판정이 서로 다릅니다", "시험은 통과했습니다", "빈 입력에 대한 동작", "바뀐 파일: src/textkit/slugify.py",
                     "+def slugify"):
        p.see(evidence, 5)
    assert p.js("innerWidth") == 360 and p.js(OVERFLOW.replace("WIDTH", "360")) == [], "가로로 넘치는 요소가 없다"
    small = p.js("[...document.querySelectorAll('button')].filter(b => b.getBoundingClientRect().height < 44).length")
    assert small == 0, "손가락으로 누를 수 있는 크기"
    if out := os.environ.get("HN_SHOT_DIR"):
        p.shot(f"{out}/narrow-final-approval.png")
    p.type("#reason", "빈 입력 시험 필요")
    p.click("거절")
    p.see("최종 승인을 거절했습니다")
    assert server.refs(task) == ([], [])


@needs_browser
def test_start_from_browser_and_double_submit(server, chromium):
    p = chromium.page(link(server))
    p.see("demo")
    p.js("document.querySelector('.list a').click()")
    p.type("#task", TASK)
    p.js("(() => { const f = document.querySelector('form'); f.requestSubmit(); f.requestSubmit(); f.requestSubmit(); })()")
    p.see("파일 쓰기를 승인할까요?")
    tasks = server.get("/tasks", target="demo")
    assert len(tasks) == 1 and tasks[0]["live"] is False
    server.to_final(tasks[0]["id"])
    finish(server, tasks[0]["id"])
    assert count(server.events(tasks[0]["id"]), "design", "step_started") == 1


@needs_browser
@pytest.mark.server(scenario="bidi")
def test_hidden_direction_marks_are_visible_before_approval(server, chromium):
    """보이는 코드와 실제 코드를 다르게 만드는 문자는 승인 화면에 드러난다."""
    task = server.new_task()
    server.post(f"/approvals/{server.pending(task, 'tool')['id']}/deny", reason="x")
    p = chromium.page(link(server, task))
    p.see("src/textkit/slugify.py 파일에")
    shown = "# \\u202e숨긴 글\\u2066\\u200b\\u3164\\ue0041"
    assert shown in p.text()
    p.click("승인")
    p.see("이 결과를 확정할까요?")
    p.until(f"document.body.innerText.split({json.dumps(shown)}).length > 1")
    assert not any(c in p.text() for c in "\u202e\u2066\u200b\u3164\U000e0041")


@needs_browser
def test_late_response_does_not_bring_back_an_old_screen(server, chromium):
    """먼저 보낸 상태 조회의 응답이 나중에 도착해도 최신 화면을 덮지 않는다."""
    task = server.new_task()
    p = chromium.page(link(server, task))
    p.see("NOTES.md 파일에")
    p.js(f"""(() => {{ const real = window.fetch; let first = true;
        const old = real('/tasks/{task}').then(r => r.text());  // 결정하기 전 상태
        window.fetch = async (...a) => {{
          if (!first || a[0] !== '/tasks/{task}') return real(...a);
          first = false; const body = await old; await new Promise(f => setTimeout(f, 2500));
          window.lateDone = true; return new Response(body, {{headers: {{'Content-Type': 'application/json'}}}}); }};
        return old.then(() => 0); }})()""")
    server.post(f"/approvals/{server.pending(task)['id']}/deny", reason="x")
    p.see("src/textkit/slugify.py 파일에")
    p.until("window.lateDone")
    time.sleep(0.3)
    assert "src/textkit/slugify.py 파일에" in p.text()


@needs_browser
def test_cancel_from_browser_asks_first(server, chromium):
    task = server.new_task()
    p = chromium.page(link(server, task))
    p.see("파일 쓰기를 승인할까요?")
    p.js("window.confirm = () => false")
    p.click("작업 취소")
    time.sleep(0.5)
    assert server.get(f"/tasks/{task}")["state"] == "waiting_approval", "확인을 거절하면 취소하지 않는다"
    p.js("window.confirm = () => true")
    p.click("작업 취소")
    p.until("![...document.querySelectorAll('button')].some(b => b.textContent === '작업 취소')")
    server.wait(task, "cancelled")
    assert "cancelled" in hnctl(server, "status", task).stdout and server.refs(task) == ([], [])


ROW = """(() => {{ const li = [...document.querySelectorAll('.cast li')].find(l => l.querySelector('.who').firstChild.textContent === {0});
  return li.className + '|' + li.innerText.replace(/\\s+/g, ' '); }})()"""


def row(p, name):
    return p.js(ROW.format(json.dumps(name)))


@needs_browser
def test_first_screen_follows_decisions_without_reload(server, chromium):
    p = chromium.page(link(server), width=360, height=740)
    p.see("진행 중인 작업이 없습니다")
    assert p.js("document.title") == "HackNyang MAO"
    task = server.new_task()
    p.see("결정할 일이 1건 있습니다")
    p.see("파일 쓰기 승인: NOTES.md")
    assert p.js("document.title") == "(1) HackNyang MAO" and p.js(OVERFLOW.replace("WIDTH", "360")) == []
    waiting = server.new_task()  # 순서를 기다리는 작업은 '진행 중'이라고 세지 않는다. 앞 작업의 결정에 막혀 있다
    p.see("1건은 앞선 작업이 끝나기를 기다립니다")
    server.post(f"/tasks/{waiting}/cancel")
    p.see("최근 끝난 작업")
    server.kill9()  # 읽지 못하는 동안 '결정할 일 없음'으로 바뀌지 않고, 옛 내용임을 밝힌다
    p.see("서버에 연결할 수 없음")
    p.see("연결이 끊겨 마지막으로 확인한 상태를 보여 줍니다")
    assert "결정할 일이 1건 있습니다" in p.text()
    server.start()
    p.see("서버가 다시 시작되어 멈췄습니다")
    assert "마지막으로 확인한 상태" not in p.text()
    p.js("document.querySelector('.board a').click()")
    p.until(f"location.hash === '#/t/{task}'")
    p.see("작업이 멈췄습니다")
    assert p.js("document.title").startswith("(결정 필요) ")
    assert p.problems() == []


@needs_browser
@pytest.mark.server(scenario="review_slow")
def test_cast_explains_why_a_reviewer_waits(server, chromium):
    """기본 설정(동시 워커 1개)에서는 두 검토가 차례로 돈다. 동시에 도는 것처럼 말하지 않는다."""
    task = server.new_task()
    p = chromium.page(link(server, task))
    server.post(f"/approvals/{server.pending(task)['id']}/deny", reason="x")
    server.post(f"/approvals/{server.pending(task)['id']}/approve")
    p.see("코드 리뷰 에이전트가 일하고 있습니다")
    assert "다른 검토 에이전트 다음 차례입니다" in row(p, "요구사항 검증") and "동시에" not in p.text()
    p.see("요구사항 검증 에이전트가 일하고 있습니다")


@needs_browser
@pytest.mark.server(scenario="review_slow", HN_WORKERS="2")
def test_cast_shows_who_works_and_drops_old_results(server, chromium):
    """진행표: 동시에 도는 두 검토가 함께 '진행 중'으로 보이고, 재작업을 시작하면 앞 회차의 통과가 현재 상태로 남지 않는다."""
    task = server.new_task()
    p = chromium.page(link(server, task))
    p.see("구현 에이전트가 파일을 쓰려고 허락을 기다립니다")
    assert row(p, "구현").startswith("agent you|") and "NOTES.md" in row(p, "구현") and row(p, "시험") == "auto |3 시험엔진 대기"
    server.post(f"/approvals/{server.pending(task)['id']}/deny", reason="x")
    p.see("slugify.py 쓰기를 기다립니다")
    server.post(f"/approvals/{server.pending(task)['id']}/approve")
    p.see("두 검토 에이전트가 동시에 결과를 확인하고 있습니다")
    assert all(row(p, n).startswith("agent run fork|") for n in ("코드 리뷰", "요구사항 검증"))
    if out := os.environ.get("HN_SHOT_DIR"):
        p.shot(f"{out}/reviewing.png")
    p.see("이 결과를 확정할까요?")
    assert "통과" in row(p, "시험") and row(p, "최종 승인").startswith("me you|") and "8단계 중 7단계 끝남" in p.text()
    server.post(f"/approvals/{server.pending(task, 'final')['id']}/rework", reason="빈 입력도 처리")
    p.see("파일 쓰기를 승인할까요?")
    for name in ("시험", "정책 검사", "코드 리뷰", "요구사항 검증", "통합 판정"):
        assert "대기" in row(p, name) and "앞 회차: 통과" in row(p, name), name
    p.see("시험 통과 (앞 회차)")
    assert "8단계 중 1단계 끝남" in p.text() and p.problems() == []


@needs_browser
def test_failed_reads_do_not_leave_a_wrong_screen(server, chromium):
    """떠난 화면의 늦은 실패는 지금 화면을 지우지 않고, 마지막 조회가 실패해도 화면은 곧 실제 상태를 따라잡는다. 키보드 위치도 남는다."""
    task = server.new_task()
    first = server.pending(task)
    p = chromium.page(link(server))
    p.see("결정할 일이 1건 있습니다")
    p.js("""(() => { window.real = window.fetch; window.fetch = (...a) => String(a[0]).startsWith('/tasks?')
      ? new Promise((_, no) => setTimeout(() => { window.failed = 1; no(new Error('x')); }, 700)) : window.real(...a); })()""")
    p.js("location.hash = '#/p/demo'")
    time.sleep(0.2)
    p.js("location.hash = '#/'")
    p.until("window.failed === 1")
    time.sleep(0.3)
    assert "결정할 일이 1건 있습니다" in p.text()
    p.js(f"window.fetch = window.real; location.hash = '#/t/{task}'")
    p.see("파일 쓰기를 승인할까요?")
    p.see(first["subject"])
    p.js("[...document.querySelectorAll('button')].find((b) => b.textContent === '멈춤').focus()")
    p.js(f"""(() => {{ window.fetch = (...a) => a[0] === '/tasks/{task}' ? Promise.reject(new Error('x')) : window.real(...a); }})()""")
    server.post(f"/approvals/{first['id']}/deny", reason="x")
    server.pending(task, "tool")
    time.sleep(0.5)
    p.js("window.fetch = window.real; 0")
    p.see("slugify.py 쓰기를 기다립니다", timeout=6)
    assert p.js("document.activeElement.textContent") == "멈춤"


@needs_browser
@pytest.mark.parametrize("by", ["mouse", "space"])
def test_a_press_is_not_lost_while_the_screen_updates(server, chromium, by):
    """누르는 동안 새 기록이 와도 버튼을 바꿔치우지 않는다. 바꿔치우면 브라우저가 그 클릭을 버린다."""
    task = server.new_task()
    first = server.pending(task)
    p = chromium.page(link(server, task))
    p.see("파일 쓰기를 승인할까요?")
    x, y = p.js(f"(() => {{ const r = ({p.button('멈춤')}).getBoundingClientRect(); return [r.x + r.width / 2, r.y + r.height / 2]; }})()")
    p.js("document.querySelector('#reason').focus()")  # 누르면 여기서 초점이 떠난다. 그것을 손을 뗀 것으로 여기지 않아야 한다
    if by == "space":
        p.js(f"({p.button('멈춤')}).focus()")

    def press(down):
        if by == "mouse":
            p.cmd("Input.dispatchMouseEvent", type="mousePressed" if down else "mouseReleased", x=x, y=y, button="left", clickCount=1)
        else:
            p.cmd("Input.dispatchKeyEvent", type="keyDown" if down else "keyUp", key=" ", code="Space", windowsVirtualKeyCode=32, **({"text": " "} if down else {}))
    press(True)
    server.post(f"/approvals/{first['id']}/deny", reason="x")
    server.pending(task, "tool")
    p.until("document.querySelector('#log').textContent.includes('slugify.py 쓰기')")
    time.sleep(0.5)
    press(False)
    p.see("작업이 멈췄습니다", timeout=5)


@needs_browser
def test_a_tap_lands_on_what_was_touched(server, chromium):
    """터치: 손을 뗀 뒤에 오는 click이 그 자리에 새로 온 '작업 취소'를 누르지 않는다. 늦게 온 내용이 보이는 버튼을 밀어내지도 않는다."""
    task = server.new_task()
    server.post(f"/approvals/{server.pending(task)['id']}/deny", reason="x")
    p = chromium.page(link(server, task))
    p.see("slugify.py 쓰기를 기다립니다")
    x, y = p.js(f"(() => {{ const r = ({p.button('멈춤')}).getBoundingClientRect(); return [r.x + r.width / 2, r.y + r.height / 2]; }})()")
    p.js("window.confirm = () => { window.asked = 1; return false; }; 0")
    p.cmd("Input.dispatchTouchEvent", type="touchStart", touchPoints=[{"x": x, "y": y}])
    server.post(f"/approvals/{server.pending(task, 'tool')['id']}/approve")
    server.pending(task, "final")
    time.sleep(0.5)
    p.cmd("Input.dispatchTouchEvent", type="touchEnd", touchPoints=[])
    p.see("최종 승인 대기 중에는 실행 중인 워커가 없습니다", timeout=5)  # 누른 것은 '멈춤'이고, 서버가 그에 답했다
    p.see("이 결과를 확정할까요?")
    assert not p.js("!!window.asked")
    finish(server, task)
    p.goto(link(server))
    p.see("최근 끝난 작업")
    p.js(f"""(() => {{ const real = window.fetch; window.fetch = async (...a) => {{
      if (a[0] === '/tasks/{task}/evidence') await new Promise((r) => {{ window.go = r; }});
      return real(...a); }}; }})()""")
    p.js(f"location.hash = '#/t/{task}'")
    p.until("!!window.go")
    time.sleep(0.5)
    assert not p.js(f"!!({p.button('dotnet-console 빌드 계획')})"), "위에 들어갈 내용이 오기 전에는 누를 것을 내놓지 않는다"
    p.js("window.go(); 0")
    p.click("dotnet-console 빌드 계획")
    p.see("보내지 않는 것")


@needs_browser
def test_wording_of_rare_states(server, chromium):
    """오래 머물지 않아 화면으로 잡기 어려운 상태의 문장. 실제 app.js의 함수를 고정된 자료로 부른다."""
    from hacknyang.config import ROOT
    src = (ROOT / "hacknyang/web/app.js").read_text().split("// ── 길 찾기 ──")[0]
    p = chromium.page(link(server))
    p.see("진행 중인 작업이 없습니다")

    def say(step="", round_=0, over=(), **t):
        at = {"started_at": "2026-01-01T00:00:00Z", "ended_at": "2026-01-01T00:00:01Z", "tree": "a", "status": "done"}
        review = {"verdict": "pass", "findings": [], "summary": ""}
        results = {"design": {}, "implement": {}, "test": {"passed": True, "changed": []}, "policy": {"passed": True}, "code_review": review, "req_review": review,
                   "judge": {"route": "approve", "why": ""}}
        steps = [{"step": k, "round": 0, "result": r, **at} for k, r in results.items()]
        for k, change in over:
            steps = [{**s, **change} if s["step"] == k else s for s in steps]
        steps += [{"step": "implement", "round": 1, "result": None, **at, "status": "running"}] * round_
        task = {"state": "running", "reason": None, "step": step, "pending_approvals": [], "side_effects": [], "verify_of": None, "budget": {"unknown": []}, "steps": steps, **t}
        return p.js(f"(() => {{ {src}; const t = {json.dumps(task)}, c = castOf(t, {{}}); return [brief(t, c), Object.fromEntries(c.map((x) => [x.step, x.kind + ' ' + x.word + ' ' + x.what]))]; }})()")
    running = {"status": "running", "result": None}
    b, c = say(over=[("judge", {"result": {"route": "review", "why": ""}}), ("req_review", running)])
    assert b[0] == "요구사항 검증 에이전트가 일하고 있습니다" and c["judge"].startswith("dim 다시 검토"), "끝난 판정을 일하는 중으로 세지 않는다"
    b, c = say(round_=1)
    assert c["test"].endswith("고친 뒤 다시 확인합니다. 앞 회차: 통과")
    b, c = say(round_=1, state="cancelled", reason="user_cancel")
    assert c["test"].endswith("대기 앞 회차: 통과"), "끝난 작업이 앞으로 할 일을 말하지 않는다"
    b, c = say(step="final_approval")
    assert c["final"].startswith("run 진행 중") and b[0] == "최종 승인 단계를 진행하고 있습니다"
    log = lambda **d: p.js(f"(() => {{ {src}; return describe({json.dumps({'kind': 'usage', 'step': 'design', 'data': d})}); }})()")  # noqa: E731
    assert log(source="interrupted", cost_usd=None).startswith("미확인"), "유료 호출의 모르는 비용을 없다고 하지 않는다"
    assert log(source="plan", cost_usd=None, tokens={"input_tokens": 1200, "output_tokens": 3}) == "구독 사용 (토큰 입력 1,200, 출력 3)"
    assert "보류했습니다" in say(state="stopped", reason="cost_unknown", budget={"unknown": [{}]})[0][1]
    assert say(state="stopped", reason="cost_unknown")[0][1] == "비용을 적었습니다. 재개하면 이어서 진행합니다"


@needs_browser
def test_unreadable_is_not_shown_as_nothing(server, chromium):
    """확정한 작업의 검증 상태를 읽지 못하면 빈칸이 아니라 실패와 다시 읽기를 보여 준다."""
    task = server.new_task()
    server.to_final(task)
    finish(server, task)
    p = chromium.page(link(server))
    p.see("최근 끝난 작업")
    p.js(f"""(() => {{ window.real = window.fetch; window.fetch = (...a) => a[0] === '/tasks/{task}/evidence' ? Promise.reject(new Error('x')) : window.real(...a); }})()""")
    p.js(f"location.hash = '#/t/{task}'")
    p.see("읽지 못했습니다")
    p.js("window.fetch = window.real; 0")
    p.click("다시 읽기")
    p.see("릴리스 준비 안 됨")
    assert "읽지 못했습니다" not in p.text()
