"""LangGraph 워크플로. 다음 단계와 분기만 정한다. 실행·Git·파일 변경은 전부 Execution Manager에 요청한다.

요구사항 → 설계 → 구현 → 시험 → 정책 검사 ┬ 코드 리뷰    ┬ 통합 판정 → 최종 승인 대기 → 확정
                    ↑      │         │      └ 요구사항 검증 ┘   │           │
                    │      └ 실패 ───┴ 위반 ──────────────────→│           │
                    └──────────── 수정 계획(근거만 전달) ←──────┴ 사람의 요청┘
큰 목표면 설계가 나눈 계획을 낸다: 설계 → 계획 승인 대기 → 나눠 하기 → 합치기 → (위의) 시험부터. 나눠 맡은 일은 구현 → 시험 → 정책 검사 → 판정 → 넘기기.
판정 기준은 judge.py, 설정은 정책에 있다. 코드로 고칠 수 없는 문제는 판정 단계에서 멈춘다.
상태에는 진행 위치, 결과 참조(tree·request_id), 짧은 판단 근거만 둔다. 노드 재시도 정책은 두지 않는다.
"""
from typing import TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from .manager import REVIEWERS, Fail, Stop


class State(TypedDict, total=False):
    task_id: str
    round: int
    verify: bool
    part: bool
    draft: int
    next: str
    tree: str
    passed: bool
    route: str
    request_id: str
    decision: str
    outcome: str
    why: str


def build(manager, checkpointer):
    async def design(s):
        return await manager.goals.design(s["task_id"], s.get("draft") or 0)

    async def request_plan(s):
        return {"request_id": manager.goals.prepare_plan(s["task_id"])}

    async def await_plan(s):
        answer = interrupt({"request_id": s["request_id"]})
        return {"decision": answer["decision"], "why": "사용자의 계획 판단", **({"draft": (s.get("draft") or 0) + 1} if answer["decision"] == "rework" else {})}

    async def work(s):
        await manager.goals.work(s["task_id"])
        return {"why": "나눠 맡은 일이 끝남"}

    async def merge(s):
        return manager.goals.merge(s["task_id"])

    async def hand_in(s):
        r = manager.hand_in(s["task_id"], s["tree"])
        return {"why": "결과가 바뀌어 다시 시험"} if r.get("stale") else {"outcome": "succeeded", "why": "part_done"}

    async def implement(s):
        await manager.agent_step(s["task_id"], "implement", s["round"])
        return {"why": f"구현 완료(round {s['round']})"}

    async def test(s):
        r = await manager.test_step(s["task_id"], s["round"])
        return {"tree": r["tree"], "passed": r["passed"] is not False and not r["remaining"], "outcome": None, "decision": None,
                "why": f"시험 종료 코드 {r['exit_code']}"}

    async def policy(s):
        r = manager.policy_step(s["task_id"], s["round"], s["tree"])
        return {"passed": r["passed"], "why": "정책 검사 통과" if r["passed"] else "정책 위반"}

    def review(step):
        async def node(s):  # 병렬 분기: 같은 상태 키를 쓰지 않도록 결과는 원장에만 둔다
            await manager.review_step(s["task_id"], step, s["round"], s["tree"])
            return {}
        return node

    async def judge(s):
        d = await manager.judge_step(s["task_id"], s["round"], s["tree"])
        if d["route"] == "fail":
            raise Fail(d["code"], f"{d['why']}\n{d['evidence']}")
        if d["route"] == "hold":
            raise Stop("policy_violation", d["why"])
        return {"route": d["route"], "why": d["why"].split("\n")[0]}

    async def plan(s):
        n = manager.plan_step(s["task_id"], s["round"], s["tree"], s["request_id"] if s.get("decision") == "rework" else None)
        return {"round": n, "decision": None, "why": "근거만 전달해 재작업"}

    async def request_approval(s):
        # 승인 요청 준비는 멱등하며 interrupt 노드와 분리한다.
        return {"request_id": manager.prepare_final(s["task_id"], s["tree"])}

    async def await_approval(s):
        answer = interrupt({"request_id": s["request_id"]})  # 이 앞에서는 아무것도 바꾸지 않는다
        return {"decision": answer["decision"], "why": "사용자 최종 판단"}

    async def reject(s):
        return {"outcome": "rejected", "why": "final_rejected"}

    async def finalize(s):
        r = await manager.finalize(s["task_id"], s["tree"], s["request_id"])
        if r.get("stale"):
            return {"why": "승인 후 결과물이 바뀜 → 재시험과 새 승인"}
        return {"outcome": "succeeded", "why": "goal_partial" if r["partial"] else f"커밋 {r['commit'][:12]}"}

    g = StateGraph(State)
    for node in (design, request_plan, await_plan, work, merge, hand_in, implement, test, policy, judge, plan, request_approval, await_approval, reject, finalize):
        g.add_node(node.__name__, node)
    reviewers = list(REVIEWERS)
    for step in reviewers:
        g.add_node(step, review(step))
    g.add_conditional_edges(START, lambda s: "test" if s.get("verify") else "implement" if s.get("part") else "design", ["test", "implement", "design"])  # 재검증은 시험부터
    g.add_conditional_edges("design", lambda s: s["next"], ["implement", "request_plan", "design"])
    g.add_edge("request_plan", "await_plan")
    g.add_conditional_edges("await_plan", lambda s: {"approve": "work", "deny": "reject", "rework": "design", "recheck": "request_plan"}[s["decision"]],
                            ["work", "reject", "design", "request_plan"])
    g.add_edge("work", "merge")
    g.add_conditional_edges("merge", lambda s: s["next"], ["work", "test"])
    g.add_conditional_edges("hand_in", lambda s: END if s.get("outcome") else "test", [END, "test"])
    g.add_edge("implement", "test")
    g.add_conditional_edges("test", lambda s: "policy" if s["passed"] else "judge", ["policy", "judge"])
    g.add_conditional_edges("policy", lambda s: reviewers if s["passed"] and not s.get("part") else "judge", [*reviewers, "judge"])
    g.add_edge(reviewers, "judge")  # 두 리뷰가 모두 끝난 뒤 한 번만
    after = {"approve": "request_approval", "ask": "request_approval", "rework": "plan", "review": reviewers}
    g.add_conditional_edges("judge", lambda s: "hand_in" if s.get("part") and s["route"] == "approve" else after[s["route"]], ["request_approval", "plan", "hand_in", *reviewers])
    g.add_edge("plan", "implement")
    g.add_edge("request_approval", "await_approval")
    g.add_conditional_edges("await_approval",
                            lambda s: {"approve": "finalize", "deny": "reject", "recheck": "test", "rework": "plan"}[s["decision"]],
                            ["finalize", "reject", "test", "plan"])
    g.add_conditional_edges("finalize", lambda s: END if s.get("outcome") else "test", [END, "test"])
    g.add_edge("reject", END)
    return g.compile(checkpointer=checkpointer)
