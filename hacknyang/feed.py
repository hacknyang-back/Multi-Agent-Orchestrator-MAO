"""사무실 화면(web/office/)이 듣는 한 줄 소식: 모든 프로젝트의 진행 기록과 지금 결정할 일.

원장을 읽기만 한다. 새로 판단하는 것은 없고, 작업마다 마지막으로 보낸 seq 다음의 기록만 이어 보낸다.
첫 소식(start)은 아직 끝나지 않은 작업과 최근 끝난 작업의 기록 전체다. 끊겼다가 다시 이으면 처음부터 다시 받는다.
에이전트의 글, 시험 출력, 파일 내용은 보내지 않는다(나눠 맡은 일의 이름만 예외다. 사람이 승인한 계획에 적힌 것이다). 그것은 작업 화면이 작업 하나씩 읽는다.
"""
import json
from datetime import datetime, timezone

from . import audit
from .ledger import TERMINAL
from .remote import OPEN

# 사무실의 움직임이 되는 기록과, 그 기록에서 보내는 항목
FIELDS = {
    "state": ("from", "to", "reason", "resume_at"), "step_started": ("round", "worker"), "step_done": ("round",), "step_reused": ("round",),
    "test_result": ("passed",), "policy_result": ("passed", "violation_count"), "review_result": ("verdict",), "judge_result": ("route", "why"), "plan": ("round", "why"),
    "tool_request": ("tool", "path"), "approval_needed": ("request_id", "path"), "final_approval_requested": ("request_id",),
    "approval_decided": ("request_id", "kind", "decision", "subject"), "approval_void": ("request_id", "reason"), "approval_expired": ("request_id",),
    "usage_limit": ("worker", "until"), "usage_limit_cleared": ("worker", "why"), "worker_switched": ("from", "to"),
    "plan_ready": ("request_id",), "plan_rejected": ("again",), "part_started": ("item", "task", "again"), "merged": ("items", "left"), "merge_conflict": ("item", "paths"),
    "side_effect": ("key", "status"), "evidence_written": (), "remote_planned": ("request_id",), "remote_state": ("request_id", "from", "to"),
}
_SELECT = f"SELECT task_id, seq, ts, kind, step, data FROM events WHERE task_id=? AND seq>? AND kind IN ({','.join('?' * len(FIELDS))}) ORDER BY seq"


def order(led, task) -> int:
    """이 원장에서 몇 번째로 만든 작업인가(0부터). 구현을 맡을 냥이를 고르는 데 쓰므로 언제 다시 물어도 같아야 한다."""
    return led.one("SELECT COUNT(*) FROM tasks WHERE created_at<? OR created_at=? AND id<?", task["created_at"], task["created_at"], task["id"])[0]


class Feed:
    """구독 하나. read()는 지난번 뒤로 달라진 것을 돌려주고, 달라진 것이 없으면 None이다."""

    def __init__(self, led):
        self.led, self.seq, self.order, self.told = led, {}, {}, None

    def _events(self, task_id) -> list[dict]:
        out, at = [], ""
        for r in self.led.all(_SELECT, task_id, self.seq.get(task_id, 0), *FIELDS):
            d, at = json.loads(r["data"]), max(at, r["ts"])
            out.append({**dict(r), "data": {k: d[k] for k in FIELDS[r["kind"]] if k in d}, "at": at})
        self.seq[task_id] = out[-1]["seq"] if out else self.seq.get(task_id, 0)
        return out

    def read(self) -> dict | None:
        start, board = self.told is None, audit.board(self.led)
        shown = {t["id"]: t for t in [*board["open"], *board["recent"]]}
        for r in self.led.all(f"SELECT DISTINCT task_id FROM remote_runs WHERE state IN ({','.join('?' * len(OPEN))})", *OPEN):  # 끝난 작업의 원격 빌드
            if r["task_id"] not in shown:
                shown[r["task_id"]] = {**dict(self.led.task(r["task_id"])), "asks": []}
        for t in [t for t in shown.values() if t["state"] not in TERMINAL and not t["goal_id"]]:  # 나눠 맡은 일은 목표가 끝날 때까지 함께 보인다
            for c in self.led.all("SELECT id,target,prompt,live,worker,state,reason,resume_at,step,created_at,updated_at,goal_id,item FROM tasks WHERE goal_id=?", t["id"]):
                shown.setdefault(c["id"], {**dict(c), "asks": []})
        for t in shown.values():
            if t["id"] not in self.order:
                self.order[t["id"]] = order(self.led, t)
        events = []
        for task_id in {**self.seq, **shown}:  # 방금 목록에서 빠진 작업도 마지막 기록까지는 보낸다
            new = self._events(task_id)
            if start:  # 지나간 도구 요청은 마지막 하나(지금 하는 일)만 뜻이 있다
                last = max((e["seq"] for e in new if e["kind"] == "tool_request"), default=0)
                new = [e for e in new if e["kind"] != "tool_request" or e["seq"] == last]
            events += new
        self.seq = {k: v for k, v in self.seq.items() if k in shown}
        # 작업을 섞어 시각 순으로. 컴퓨터 시계가 뒤로 가도 한 작업 안의 순서(seq)는 바뀌지 않는다
        events = [{k: v for k, v in e.items() if k != "at"} for e in sorted(events, key=lambda e: e["at"])]
        now = {"tasks": [{**{k: t[k] for k in ("id", "target", "worker", "state", "step", "resume_at", "goal_id", "item")}, "title": audit.title(t["prompt"]), "order": self.order[t["id"]]} for t in shown.values()],
               "asks": [{**a, "task_id": t["id"]} for t in shown.values() for a in t["asks"]]}
        if not events and now == self.told:
            return None
        self.told = now
        return {"start": start, "now": datetime.now(timezone.utc).isoformat(timespec="milliseconds"), **now, "events": events}
