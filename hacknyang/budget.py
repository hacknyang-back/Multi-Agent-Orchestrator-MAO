"""호출 예산. 유료 호출마다 먼저 예상액을 예약하고, 끝나면 실제로 늘어난 만큼 정산한다.

금액은 백만분의 1 USD 정수로 더한다(소수 오차 없음). 같은 종류(live·stub·mock)끼리만 합산하므로 모의 값이 실제 예산을 쓰지 않는다.
비용을 모르는 호출은 예약을 유지한 채 그 작업의 다음 유료 호출을 막고, 사람이 금액을 확인해 정산해야 풀린다.
이미 나간 호출의 실제 청구 상한은 보장하지 않는다. 금액은 SDK 추정치이며 청구서가 아니다.
구독 호출은 청구가 없어 예약도 보류도 하지 않는다. 횟수와 토큰만 남기고, 멈추는 기준은 공급자의 한도 신호다(relay.py).
"""
import math
import uuid

from .ledger import now
from .workers import PLAN, worker_of

DEFAULTS = {"budget_usd": 1.0, "project_budget_usd": 0.0, "call_usd": 0.4, "alert_at": 0.8}
SMALLEST = 10_000  # 0.01 USD. 이보다 적게 남으면 호출을 시작하지 않는다


class Held(Exception):
    """비용을 모르는 호출이 있다."""


class Exhausted(Exception):
    """작업 또는 프로젝트 예산을 다 썼다."""


class Busy(Exhausted):
    """쓸 돈은 남았지만 지금 도는 다른 호출이 모두 예약해 두었다. 그 호출이 끝나 정산되면 풀린다."""


def micro(usd) -> int:
    return round(usd * 1_000_000)


def reported(value) -> float | None:
    """워커가 알려 준 금액. 수가 아니거나 음수·무한대면 모르는 것으로 다룬다."""
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value >= 0 else None


def usd(n) -> float:
    return round((n or 0) / 1_000_000, 6)


class Budget:
    def __init__(self, led):
        self.led = led

    @staticmethod
    def root(task) -> str:
        """나눠 맡은 일의 비용은 목표의 것이다. 나눈 만큼 상한이 늘어나면 안 된다."""
        return task["goal_id"] or task["id"]

    def _sum(self, db, mode, where, value) -> tuple[int, int]:
        """(쓴 금액 + 비용 미확인분의 예약, 진행 중인 호출의 예약)"""
        r = db.execute(
            "SELECT COALESCE(SUM(CASE state WHEN 'settled' THEN cost WHEN 'unknown' THEN reserved ELSE 0 END),0) AS spent, "
            f"COALESCE(SUM(CASE state WHEN 'reserved' THEN reserved ELSE 0 END),0) AS flying FROM calls WHERE mode=? AND {where} "
            f"AND COALESCE(worker,'') NOT IN ({','.join('?' * len(PLAN))})", (mode, value, *PLAN)).fetchone()
        return int(r["spent"]), int(r["flying"])

    def _scopes(self, task, opts):
        yield "작업", "task_id IN (SELECT id FROM tasks WHERE COALESCE(goal_id,id)=?)", self.root(task), micro(opts["budget_usd"])
        if opts["project_budget_usd"]:
            yield "프로젝트", "target=?", task["target"], micro(opts["project_budget_usd"])

    def reserve(self, task, step, round_, attempt, mode, opts, worker=None) -> tuple[str, float | None]:
        """한 트랜잭션에서 남은 금액을 보고 예약한다. 병렬 분기가 같은 돈을 두 번 쓰지 못한다. (호출 ID, 예약액 USD 또는 구독이면 None)"""
        worker, call_id = worker or worker_of(task), uuid.uuid4().hex[:16]

        def record(db, amount):
            db.execute("INSERT INTO calls(id,task_id,target,step,round,attempt,mode,reserved,state,started_at,worker) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                       (call_id, task["id"], task["target"], step, round_, attempt, mode, amount, "reserved", now(), worker.key))
        with self.led.tx() as db:
            if worker.billing == "plan":
                record(db, 0)
                return call_id, None
            if held := self.unknown(self.root(task)):
                raise Held(f"호출 {held[0]['id']}({held[0]['step']})의 비용을 확인하지 못했습니다. 예약 {usd(held[0]['reserved']):.2f} USD를 유지합니다")
            left = []
            for name, col, value, limit in self._scopes(task, opts):
                spent, flying = self._sum(db, mode, col, value)
                if limit - spent - flying < SMALLEST:
                    raise (Busy if limit - spent >= SMALLEST else Exhausted)(f"{name} 예산 {usd(limit):.2f} USD 가운데 {usd(spent):.4f} USD를 썼고 {usd(flying):.4f} USD가 예약되어 있습니다")
                left.append(limit - spent - flying)
            amount = min(micro(opts["call_usd"]), *left)
            record(db, amount)
        return call_id, usd(amount)

    def settle(self, db, call_id, total_usd, source, seq) -> float | None:
        """공급자가 알려 준 세션 누적액에서 이 호출이 늘린 만큼만 적는다. 같은 보고가 다시 와도 결과는 같다.

        누적값은 정상 종료한 세션에서만 이어진다. 앞선 값보다 작으면 계수기가 처음부터 다시 센 것이므로 전액을 더한다.
        """
        call = db.execute("SELECT * FROM calls WHERE id=?", (call_id,)).fetchone()
        if total_usd is None:
            return None  # close()가 미확인으로 남긴다
        total = micro(total_usd)
        prev = db.execute("SELECT total FROM calls WHERE session_id=? AND id<>? AND total IS NOT NULL ORDER BY seq DESC LIMIT 1",
                          (call["session_id"], call_id)).fetchone()
        before = prev["total"] if prev else 0
        cost = total - before if total >= before else total
        db.execute("UPDATE calls SET state='settled', total=?, cost=?, source=?, seq=?, ended_at=? WHERE id=?",
                   (total, cost, source, seq, now(), call_id))
        return usd(cost)

    def is_plan(self, db, call_id) -> bool:
        return db.execute("SELECT worker FROM calls WHERE id=?", (call_id,)).fetchone()[0] in PLAN

    def settle_plan(self, db, call_id, seq=None):
        """구독 호출이 끝났다. 금액이 없으므로 확인할 것도 없다."""
        db.execute("UPDATE calls SET state='settled', source='plan', seq=?, ended_at=? WHERE id=?", (seq, now(), call_id))

    def close(self, db, call, called: bool) -> bool:
        """사용량을 받지 못하고 끝난 호출. 공급자를 부르지 않은 것이 확실하면 예약을 풀고, 아니면 미확인으로 남긴다."""
        state = "unknown" if called else "released"
        # 모의 호출은 청구가 없으므로 미확인이어도 예산을 붙잡지 않는다
        reserved = call["reserved"] if called and call["mode"] != "mock" else 0
        db.execute("UPDATE calls SET state=?, reserved=?, ended_at=? WHERE id=?", (state, reserved, now(), call["id"]))
        return called

    def doubt(self, db, call_id, reserved):
        """받은 보고를 믿을 수 없어 미확인으로 되돌리고 예약을 다시 잡는다."""
        db.execute("UPDATE calls SET state='unknown', total=NULL, cost=NULL, reserved=? WHERE id=?", (reserved, call_id))

    def unknown(self, task_id):
        """이 작업과, 목표라면 나눠 맡은 일까지에서 비용을 모르는 호출."""
        return self.led.all("SELECT * FROM calls WHERE task_id IN (SELECT id FROM tasks WHERE id=? OR goal_id=?) AND state='unknown' "
                            "AND mode<>'mock' ORDER BY started_at", task_id, task_id)

    def alerts(self, db, task, mode, opts):
        """경보점을 처음 넘은 범위. 같은 작업에서 같은 범위는 한 번만 알린다."""
        for name, col, value, limit in self._scopes(task, opts):
            spent, _ = self._sum(db, mode, col, value)
            if spent >= limit * opts["alert_at"]:
                yield {"scope": name, "spent_usd": usd(spent), "limit_usd": usd(limit), "alert_at": opts["alert_at"]}

    def view(self, task, mode, opts) -> dict:
        if worker_of(task).billing == "plan":
            return {"mode": mode, "scopes": [], "unknown": []}
        out = {"mode": mode, "scopes": [], "unknown": [{"id": c["id"], "step": c["step"], "reserved_usd": usd(c["reserved"])}
                                                      for c in self.unknown(self.root(task))]}
        for name, col, value, limit in self._scopes(task, opts):
            spent, flying = self._sum(self.led.db, mode, col, value)
            out["scopes"].append({"scope": name, "limit_usd": usd(limit), "spent_usd": usd(spent), "reserved_usd": usd(flying),
                                  "alert": spent >= limit * opts["alert_at"]})
        return out
