"""공급자와 워커의 장애. 실제 Claude CLI와 Codex CLI를 샌드박스에서 돌리고 API만 로컬 스텁이다. 공급자로 나가는 호출은 0회다."""
import os
import signal
import subprocess
import time
from pathlib import Path

import pytest

import stub_api
from test_workers import finish, needs_codex, plan, start  # noqa: F401 — 픽스처

BOTH = pytest.mark.parametrize("worker", ["claude", pytest.param("codex", marks=needs_codex)])


def scopes(s):
    label = f"hn-{(s.data / 'instance_id').read_text().strip()}-*"
    out = subprocess.run(["systemctl", "--user", "list-units", "--type=scope", "--no-legend", "--plain", label], capture_output=True, text=True).stdout
    return [line.split()[0] for line in out.splitlines()]


def stub(s, worker):
    return s.claude if worker == "claude" else s.codex


def adds_up(s, t, asked):
    """끝까지 간 작업의 토큰 = 스텁이 실제로 준 답의 합. 한 답은 입력 100, 출력 20이다."""
    u = s.get(f"/tasks/{t}")["usage"]
    assert (u["tokens"]["input_tokens"], u["tokens"]["output_tokens"]) == (asked * 100, asked * 20), u


@BOTH
@pytest.mark.parametrize("fault", ["cut", "garbage"])
def test_a_passing_fault_is_retried(plan, worker, fault):  # noqa: F811
    """답이 한 번 잘리거나 깨지면 공식 CLI가 다시 묻는다. 작업은 멈추지 않고, 받지 못한 답은 사용량에 넣지 않는다."""
    api = stub(plan, worker)
    api.faults = [None, getattr(stub_api, fault)]
    t = start(plan, worker)
    v = finish(plan, t)
    assert v["attempt"] == 2 and not v["last_error"], "최종 승인 뒤의 확정까지 두 번. 장애로 늘지 않는다"
    adds_up(plan, t, sum("count_tokens" not in p for p, *_ in api.requests) - 1)


@BOTH
def test_a_lasting_fault_stops_with_the_cause_and_can_be_resumed(plan, worker):  # noqa: F811
    """공급자가 계속 과부하여도 '시간 안에 끝나지 않았습니다'라고만 해서 까닭을 알 수 없었다."""
    plan.stop()
    plan.start(HN_STEP_TIMEOUT="25")
    api = stub(plan, worker)
    api.faults = [None] + [stub_api.overloaded] * 500
    t = start(plan, worker)
    v = plan.wait(t, "stopped", timeout=60)
    assert "529" in v["last_error"], v["last_error"]
    assert not scopes(plan) and not [c for c in v["steps"] if c["status"] == "done"]
    api.faults = []
    plan.stop()
    plan.start()  # 짧은 제한 시간은 장애를 볼 때만
    plan.post(f"/tasks/{t}/resume")
    assert finish(plan, t)["state"] == "succeeded"


def kill_worker(s):
    unit, = scopes(s)
    group = subprocess.run(["systemctl", "--user", "show", "-p", "ControlGroup", "--value", unit], capture_output=True, text=True).stdout.strip()
    for pid in Path(f"/sys/fs/cgroup{group}/cgroup.procs").read_text().split():
        try:
            os.kill(int(pid), signal.SIGKILL)
        except ProcessLookupError:
            pass  # 부모와 함께 이미 끝났다


def test_a_claude_worker_killed_right_after_asking(plan):  # noqa: F811
    """CLI가 대화를 파일에 쓰기 전에 죽으면 이어 쓸 대화가 없어, 재개해도 'No conversation found'로 다시 멈췄다(v0.3.0부터의 결함)."""
    plan.claude.faults = [stub_api.silent]
    t = start(plan, "claude")
    end = time.time() + 40
    while not ([p for p, *_ in plan.claude.requests if "count_tokens" not in p] and any(e["kind"] == "started" for e in plan.events(t))):
        assert time.time() < end
        time.sleep(0.02)
    kill_worker(plan)
    plan.wait(t, "stopped", timeout=20)
    first = next(e["data"]["session_id"] for e in plan.events(t) if e["kind"] == "started")
    for f in (plan.data / "sessions" / t).rglob(f"{first}.jsonl"):
        f.unlink()  # 아직 쓰지 못한 순간. 느린 컴퓨터에서는 이미 썼을 수 있어 그 상황을 만든다
    plan.post(f"/tasks/{t}/resume")
    assert finish(plan, t)["state"] == "succeeded"
    again = [e["data"] for e in plan.events(t) if e["kind"] == "session_restarted"]
    assert [d["session_id"] for d in again] == [first], "조용히 새로 시작하지 않고 원장에 남긴다"


def test_a_claude_worker_killed_before_it_saved_the_talk(plan):  # noqa: F811
    """도구를 한 번 쓴 뒤라도 CLI가 대화를 파일에 쓰기 전에 죽을 수 있다. 읽기만 했으면 새 세션으로 다시 묻는다. 열여섯 번에 두 번꼴로 나던 것을 늘 나게 만든다."""
    plan.claude.faults = [None, stub_api.silent]
    t = start(plan, "claude")
    end = time.time() + 40
    while len([p for p, *_ in plan.claude.requests if "count_tokens" not in p]) < 2:
        assert time.time() < end
        time.sleep(0.05)
    kill_worker(plan)
    plan.wait(t, "stopped", timeout=20)
    first = next(e["data"]["session_id"] for e in plan.events(t) if e["kind"] == "started")
    talk, = (plan.data / "sessions" / t).rglob(f"{first}.jsonl")
    talk.write_text('{"type":"queue-operation"}\n')
    plan.post(f"/tasks/{t}/resume")
    assert finish(plan, t)["state"] == "succeeded"
    assert [e["data"]["session_id"] for e in plan.events(t) if e["kind"] == "session_restarted"] == [first]


@BOTH
def test_a_worker_killed_while_the_model_thinks(plan, worker):  # noqa: F811
    """모델의 답을 기다리는 워커가 갑자기 죽어도(메모리 부족 등) 호출을 정산하고 멈춘다. 재개하면 이어서 끝낸다."""
    api = stub(plan, worker)
    api.faults = [None, stub_api.silent]
    t = start(plan, worker)
    end = time.time() + 40
    while len([p for p, *_ in api.requests if "count_tokens" not in p]) < 2:
        assert time.time() < end
        time.sleep(0.05)
    kill_worker(plan)
    v = plan.wait(t, "stopped", timeout=20)
    assert v["reason"] == "runner_exit" and v["usage"]["tokens_unknown"] == 1 and not scopes(plan), (v["reason"], v["usage"])
    plan.post(f"/tasks/{t}/resume")
    assert finish(plan, t)["state"] == "succeeded"
