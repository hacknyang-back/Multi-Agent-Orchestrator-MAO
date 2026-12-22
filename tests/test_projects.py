"""여러 프로젝트를 함께 돌릴 때: 서로 막지 않기, 프로젝트별 진행 상태, 에이전트별 시간과 사용량. 모두 Fake 워커(유료 호출 0회)."""
import json
import time

import pytest

from conftest import TASK
from hacknyang import audit
from hacknyang.ledger import tally
from test_audit import engine  # noqa: F401 — 픽스처
from test_policy import two  # noqa: F401 — 픽스처
from test_web import chromium, hnctl, link, needs_browser  # noqa: F401 — 픽스처


def start(s, target):
    return s.post("/tasks", 201, target=target, task=TASK)["id"]


def state(s, task):
    return s.get(f"/tasks/{task}")["state"]


# ── 서로 막지 않기 ──

@pytest.mark.server(HN_WORKERS="2")
def test_a_waiting_project_does_not_block_another(two):  # noqa: F811
    """작업은 프로젝트와 상관없이 하나씩 돌아서, 한 프로젝트가 승인을 기다리면 HN_WORKERS=2여도 다른 프로젝트가 모두 멈췄다."""
    a = start(two, "demo")
    two.pending(a, "tool")
    a2, b = start(two, "demo"), start(two, "demo-b")
    assert two.pending(b, "tool")["subject"] == "NOTES.md"
    assert state(two, a) == "waiting_approval" and state(two, a2) == "queued", "같은 프로젝트 안에서는 하나씩"
    two.to_final(b)
    two.post(f"/approvals/{two.pending(b, 'final')['id']}/approve")
    two.wait(b, "succeeded")
    assert two.get(f"/tasks/{a}")["pending_approvals"][0]["subject"] == "NOTES.md", "다른 프로젝트의 확정이 이쪽 요청을 건드리지 않는다"
    log = two.repo_b, two.repo
    assert (log[0] / ".git/refs/heads/hn" / b).exists() and not (log[1] / ".git/refs/heads/hn" / b).exists()


def test_a_long_queue_does_not_starve_another_project(two):  # noqa: F811
    """한 프로젝트에 쌓인 작업이 모두 끝나야 다른 프로젝트가 시작했다. 이제 프로젝트끼리 번갈아 돈다."""
    first = start(two, "demo")
    two.pending(first, "tool")
    second, third, other = start(two, "demo"), start(two, "demo"), start(two, "demo-b")
    two.post(f"/tasks/{first}/cancel")
    two.pending(other, "tool")
    assert [state(two, t) for t in (second, third)] == ["queued", "queued"], "기본은 여전히 한 번에 하나"
    two.post(f"/tasks/{other}/cancel")
    two.pending(second, "tool")
    assert state(two, third) == "queued", "같은 프로젝트 안에서는 시작한 순서대로"


def test_a_mistake_in_targets_file_is_explained_and_contained(two):  # noqa: F811
    """targets.toml의 오타 하나로 모든 화면과 명령이 까닭 없이 500이 되었다."""
    f = two.data.parent / "targets.toml"
    good = f.read_text()
    head, b = good.split("[demo-b]")
    f.write_text(head + "[demo-b]" + b.replace("repo =", "repos ="))
    shown = {t["name"]: t for t in two.get("/targets")["targets"]}
    assert shown["demo"]["problem"] is None and "repo" in shown["demo-b"]["problem"]
    r = two.http.post("/tasks", json={"target": "demo-b", "task": TASK})
    assert r.status_code == 409 and "[demo-b]" in r.json()["detail"]["message"], r.text
    task = start(two, "demo")
    two.pending(task, "tool")  # 다른 프로젝트는 그대로 돈다
    f.write_text(good + "\n[broken\n")
    r = two.http.get("/targets")
    assert r.status_code == 409 and "targets.toml" in r.json()["detail"]["message"] and "line" in r.json()["detail"]["message"], r.text
    assert "targets.toml" in hnctl(two, "start", "--target", "demo", "--task", "x").stderr
    two.post(f"/tasks/{task}/cancel")
    assert state(two, task) == "cancelled"
    why, = [e["data"]["error"] for e in two.events(task) if e["kind"] == "cleanup_failed"]
    assert "읽지 못했습니다" in why and "목록" not in why, why


def test_an_unfinished_project_does_not_stop_the_others(two):  # noqa: F811
    """한 칸에 test_cmd가 빠졌다고 정책을 적용하지 못해, 멀쩡한 프로젝트까지 시작할 수 없었다."""
    f, policy = two.data.parent / "targets.toml", two.data.parent / "policy.toml"
    head = f.read_text().split("[demo-b]")[0]
    f.write_text(f'{head}[demo-b]\nrepo = "{two.data.parent / "elsewhere"}"\n')
    policy.write_text(policy.read_text().replace('version = "2026-12-20.5"', 'version = "2026-12-20.6"'))
    assert two.post("/policy/apply")["n"] == 2
    two.pending(start(two, "demo"), "tool")
    f.write_text(f'{head}[demo-b]\nrepo = "{policy.parent}"\n')  # 빠진 칸이 있어도 정책 파일이 그 저장소 안이면 막는다
    r = two.http.post("/policy/apply")
    assert r.status_code == 409 and "demo-b" in r.json()["detail"]["message"], r.text


# ── 시간과 사용량 ──

def test_downtime_is_not_working_or_waiting_time(server):
    """서버가 꺼져 있던 시간을 '실행'이나 '승인 대기'로 세었다."""
    t = server.new_task()
    server.pending(t, "tool")
    time.sleep(2.5)  # 살아 있었다는 표시는 1초마다 남으므로 그만큼 짧게 셀 수 있다
    server.kill9()
    time.sleep(4)
    server.start()
    m = server.get(f"/tasks/{t}")["metrics"]
    assert 1.0 <= m["approval_wait_s"] < 4.5 and m["stopped_s"] >= 3.5 and m["active_s"] < 3.5, m
    assert m["role_s"]["implement"] < 1.5, "워커가 일한 시간에도 넣지 않는다"
    assert abs(m["active_s"] + m["approval_wait_s"] + m["stopped_s"] + m["queued_s"] - m["elapsed_s"]) < 0.5


def test_step_time_leaves_out_the_person(server):
    """'구현 12분 걸림'에 사람이 승인을 고민한 시간이 들어 있었다."""
    t = server.new_task()
    server.pending(t, "tool")
    time.sleep(2)
    server.to_final(t)
    s = next(s for s in server.get(f"/tasks/{t}")["steps"] if s["step"] == "implement")
    assert s["wait_s"] >= 2, s


def ev(seq, step, call, tokens, source="plan", cost=None):
    return {"seq": seq, "step": step, "kind": "usage", "data": {"call_id": call, "source": source, "session_id": call, "cost_usd": cost, "tokens": tokens}}


def test_usage_by_agent_and_worker():
    """구독 호출은 에이전트별 사용량이 없었고, 끊긴 호출의 토큰이 합계에서 말없이 빠졌다."""
    u = tally([ev(1, "design", "a", {"input_tokens": 10, "output_tokens": 1}), ev(2, "implement", "b", None),
               ev(3, "implement", "c", {"input_tokens": 7, "output_tokens": 2})], {"a": "claude", "b": "claude", "c": "codex"})
    assert u["tokens"] == {"input_tokens": 17, "output_tokens": 3} and u["tokens_unknown"] == 1
    assert u["by_step"]["implement"] == {"calls": 2, "cost_usd": None, "cost_unknown": False, "tokens": {"input_tokens": 7, "output_tokens": 2}, "tokens_unknown": 1}
    assert u["by_worker"] == {"claude": {"calls": 2, "tokens": {"input_tokens": 10, "output_tokens": 1}, "tokens_unknown": 1},
                              "codex": {"calls": 1, "tokens": {"input_tokens": 7, "output_tokens": 2}, "tokens_unknown": 0}}


def test_parts_add_up_to_the_whole(server):
    """화면에 나오는 집계를 원장의 원자료에서 따로 계산해 맞춘다."""
    t = server.new_task()
    server.pending(t, "tool")
    server.post(f"/tasks/{t}/pause")
    server.post(f"/tasks/{t}/resume")
    server.to_final(t)
    v, events = server.get(f"/tasks/{t}"), server.events(t)
    u, m = v["usage"], v["metrics"]
    reports = {e["data"]["call_id"]: e["data"] for e in events if e["kind"] == "usage"}
    begun = [e for e in events if e["kind"] == "started"]
    assert u["calls"] == len(reports) == len(begun) == sum(r["calls"] for r in u["by_step"].values()) == sum(r["calls"] for r in u["by_worker"].values())
    for k in ("input_tokens", "output_tokens"):
        want = sum((r["tokens"] or {}).get(k, 0) for r in reports.values())
        assert u["tokens"][k] == want == sum(r["tokens"].get(k, 0) for r in u["by_step"].values()) == u["by_worker"]["mock"]["tokens"][k]
    assert u["tokens_unknown"] == sum(not r["tokens"] for r in reports.values()) == 1, "멈춘 호출의 토큰은 모른다"
    assert abs(m["active_s"] + m["approval_wait_s"] + m["stopped_s"] + m["queued_s"] - m["elapsed_s"]) < 0.5
    assert sum(m["role_s"].values()) <= m["active_s"] + 0.5, "차례로 돌면 역할별 합은 실행 시간을 넘지 않는다"


# ── 프로젝트별 진행 상태 ──

def test_cli_board_sums_up_each_project(two):  # noqa: F811
    a, b = start(two, "demo"), start(two, "demo-b")
    two.pending(a, "tool")
    out = hnctl(two, "board").stdout
    assert "demo: 결정할 일 1건" in out and "demo-b: 순서 대기 1건" in out
    two.post(f"/tasks/{b}/cancel")


@needs_browser
def test_screens_show_each_project(two, chromium):  # noqa: F811
    """첫 화면은 프로젝트마다 '작업 N건'뿐이었고, 프로젝트 화면은 연 뒤로 바뀌지 않았다."""
    a, b = start(two, "demo"), start(two, "demo-b")
    two.pending(a, "tool")
    p = chromium.page(link(two))
    row = lambda name, text: p.until(f"([...document.querySelectorAll('main a')].find((x) => x.hash === '#/p/{name}')?.innerText ?? '').includes('{text}')")  # noqa: E731
    row("demo", "결정할 일 1건")
    row("demo-b", "순서 대기 1건")
    p.js("location.hash = '#/p/demo-b'")
    p.until("!!document.querySelector('textarea') && document.querySelector('.tasks').innerText.includes('순서 대기')")
    p.js("document.querySelector('textarea').value = '쓰던 글'")
    two.post(f"/tasks/{b}/cancel")
    p.until("document.querySelector('.tasks').innerText.includes('취소')")
    assert p.js("document.querySelector('textarea').value") == "쓰던 글", "목록만 바꾼다. 쓰던 요청은 그대로 둔다"


@needs_browser
def test_refreshing_keeps_focus_and_tells_the_cause(two, chromium):  # noqa: F811
    """작업 상태가 바뀌면 그 줄에 있던 키보드 위치를 잃었고, targets.toml 오류를 '서버에 연결할 수 없음'이라고 했다."""
    f = two.data.parent / "targets.toml"
    good, a = f.read_text(), start(two, "demo")
    two.pending(a, "tool")
    p = chromium.page(link(two))
    p.see("결정할 일이")
    p.js("location.hash = '#/p/demo'")
    p.until(f"!!document.querySelector('.tasks a[href=\"#/t/{a}\"]')")
    p.js(f"document.querySelector('.tasks a[href=\"#/t/{a}\"]').focus()")
    two.post(f"/tasks/{a}/cancel")
    p.until("document.querySelector('.tasks').innerText.includes('취소')")
    assert p.js("document.activeElement.getAttribute('href')") == f"#/t/{a}"
    f.write_text(good + "\n[broken\n")
    p.until("document.getElementById('link').innerText.includes('새로 읽지 못함') && document.getElementById('toast').innerText.includes('targets.toml')")
    p.js("location.hash = '#/'")
    p.see("targets.toml")
    f.write_text(good)
    p.see("진행 중인 작업이 없습니다")  # 고치면 첫 화면이 스스로 돌아온다
