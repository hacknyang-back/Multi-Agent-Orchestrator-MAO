"""지휘: 큰 목표를 나눈 계획을 확인하고, 일마다 작업을 만들어 함께 돌리고, 결과를 합친다.

목표도 작업 하나이고 나눠 맡은 일도 작업 하나다(tasks.goal_id, tasks.item). 그래서 작업 폴더, 쓰기 승인, 시험, 재작업, 한도, 복구는 모두
manager.py의 것을 그대로 쓴다. 여기서 정하는 것은 셋뿐이다: 무엇을 언제 시작하나, 어떻게 합치나, 무엇이 남았나.

지키는 것
- 사람이 승인한 계획만 실행한다. 승인은 보여 준 계획의 지문에 묶인다.
- 끝났는지는 워커의 말이 아니라 계획의 목록에서 출발해 원장과 실제 Git으로 센다(account). 최종 승인 요청을 만들 때와 확정하기 직전에 다시 센다.
- 맡은 일의 결과는 refs/hn-parts/<작업>에만 둔다. 브랜치 hn/<목표>는 합친 결과를 시험하고 사람이 승인한 뒤에만 생긴다.
"""
import asyncio
import json
import uuid
from datetime import datetime, timezone

from . import gitops, sandbox, split
from .ledger import ACTIVE, now
from .workers import worker_of

RESERVE_MB = 1024  # 서버와 화면, 다른 프로그램 몫으로 남기는 메모리
WORD = {"done": "끝남", "queued": "시작 준비", "running": "하는 중", "asking": "쓰기 승인 대기", "limit": "한도 대기", "stopped": "멈춤",
        "failed": "실패", "blocked": "앞의 일이 끝나지 않아 시작하지 못함", "waiting": "앞의 일을 기다림", "ready": "차례를 기다림", "lost": "고치는 동안 결과가 사라짐"}


class Conductor:
    def __init__(self, manager, stop, fail):
        self.m, self.led, self.cfg, self.Stop, self.Fail = manager, manager.led, manager.cfg, stop, fail

    def _repo(self, task):
        return self.cfg.target(task["target"])["repo"]

    # ───────────── 계획 ─────────────

    def _draft(self, gid):
        """마지막으로 받은 설계의 (회차, 답)."""
        r = self.led.one("SELECT round, result FROM step_runs WHERE task_id=? AND step='design' AND status='done' ORDER BY round DESC LIMIT 1", gid)
        return (r["round"], json.loads(r["result"])["result"]) if r else (0, None)

    def _check(self, goal, items, eff):
        repo = self._repo(goal)
        return split.check(items, eff.path_rules, lambda p: gitops.has_file(repo, goal["base_commit"], p), str(self.m.worktree(goal["id"])))

    async def design(self, gid, draft) -> dict:
        """설계를 받고 다음 길을 정한다: 한 줄로(implement), 나눈 계획의 승인으로(request_plan), 다시 세우기(design)."""
        goal, r = self.led.task(gid), await self.m.agent_step(gid, "design", draft)
        items, why = split.read(r["result"]) if goal["split"] else (None, None)
        if why is None and (items is None or len(items) == 1):
            return {"next": "implement", "why": "설계 완료"}
        bad = [why] if why else self._check(goal, items, self.m._guard(gid))[1]
        if not bad:
            return {"next": "request_plan", "why": f"일 {len(items)}개로 나눈 계획"}
        again = draft < split.MAX_DRAFTS
        self.led.event(gid, "engine", "plan_rejected", {"draft": draft, "problems": bad[:20], "again": again}, "split")
        if not again:
            raise self.Fail("plan_rejected", "나눈 계획을 쓸 수 없습니다:\n" + "\n".join(f"- {b}" for b in bad[:20]))
        return {"next": "design", "draft": draft + 1, "why": "나눈 계획을 거절해 다시 세움"}

    def redraft_why(self, gid) -> str:
        """앞의 계획을 쓰지 않은 까닭: 검사가 거절했거나 사람이 고쳐 달라고 했거나."""
        for e in self.led.all("SELECT kind, data FROM events WHERE task_id=? AND kind IN ('plan_rejected','approval_decided') ORDER BY seq DESC", gid):
            d = json.loads(e["data"])
            if e["kind"] == "plan_rejected":
                return "\n".join(f"- {p}" for p in d["problems"])
            if d["decision"] == "rework":
                return f"사용자가 요청했다: {d['reason']}"
        return ""

    def prepare_plan(self, gid) -> str:
        """계획의 승인 요청을 멱등하게 만든다. 같은 계획에는 요청이 하나만 있다."""
        eff, goal, (draft, text) = self.m._guard(gid), self.led.task(gid), self._draft(gid)
        items, bad = self._check(goal, split.read(text)[0], eff)
        if bad:  # 계획을 세운 뒤 정책이 바뀌었다
            raise self.Fail("plan_rejected", "나눈 계획을 쓸 수 없습니다:\n" + "\n".join(f"- {b}" for b in bad))
        h = split.digest(items, goal["base_commit"], goal["prompt"])
        if ap := self.led.one("SELECT id FROM approvals WHERE task_id=? AND step='split' AND input_hash=? AND policy_hash=? AND state='pending'", gid, h, eff.hash):
            return ap["id"]
        summary = {"plan": {"items": items, "notes": split.notes(items), "together": min(self.cfg.parts, len(items))}, "base": goal["base_commit"],
                   "judge": {"used": draft, "limit": split.MAX_DRAFTS, "unresolved": []},
                   "unverified": [] if goal["live"] else ["워커가 Fake(모의)입니다. 실제 AI가 세운 계획이 아닙니다"]}
        raw = json.dumps(summary, ensure_ascii=False)
        if self.led.redact(raw) != raw:  # 지워서 보여 준 것을 승인하게 하지 않는다
            raise self.Fail("plan_rejected", "나눈 계획에 키나 토큰처럼 보이는 값이 들어 있습니다")
        rid = uuid.uuid4().hex
        with self.led.tx() as db:
            self.led.void_pending(db, gid, kinds=("final",), why="superseded")
            db.execute("INSERT INTO approvals(id,task_id,attempt,kind,step,subject,input_hash,summary,state,created_at,policy_hash) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                       (rid, gid, self.led.attempt(gid), "final", "split", f"일 {len(items)}개로 나눈 계획", h, raw, "pending", now(), eff.hash))
            db.execute("UPDATE tasks SET step='plan_approval', updated_at=? WHERE id=?", (now(), gid))
            self.led._event(db, gid, "engine", "plan_ready", {"request_id": rid, "items": [{"id": i["id"], "what": i["what"][:200], "after": i["after"]} for i in items]}, "split")
        return rid

    def plan(self, gid) -> list[dict] | None:
        """사람이 승인한 계획. 승인한 뒤 달라졌으면 쓰지 않는다."""
        ap = self.led.one("SELECT * FROM approvals WHERE task_id=? AND step='split' AND state='approved' ORDER BY created_at DESC LIMIT 1", gid)
        if ap is None:
            return None
        goal, items = self.led.task(gid), json.loads(ap["summary"])["plan"]["items"]
        if split.digest(items, goal["base_commit"], goal["prompt"]) != ap["input_hash"]:
            raise self.Stop("approval_mismatch", "승인한 계획과 기록된 계획이 다릅니다. 실행하지 않습니다")
        return items

    def as_text(self, task, items) -> str:
        """워커와 검토자에게 보여 주는 계획. 끝난 것만 모을 때는 빠진 일을 빠졌다고 말한다."""
        gone = {i["id"] for i in self.state(task["id"], items) if i["state"] != "done"} if task["partial"] else set()
        text = split.as_text([i for i in items if i["id"] not in gone])
        return text + (f"\n\n아래 일은 끝나지 않아 이번 결과에 들어 있지 않다. 사용자가 알고 있다. 없다고 지적하거나 대신 만들지 마라.\n{split.as_text([i for i in items if i['id'] in gone])}" if gone else "")

    def item(self, task) -> dict:
        """이 작업이 맡은 일."""
        return next(i for i in self.plan(task["goal_id"]) if i["id"] == task["item"])

    # ───────────── 지금 어디까지 ─────────────

    def _children(self, gid):
        return self.led.all("SELECT * FROM tasks WHERE goal_id=? ORDER BY created_at, id", gid)

    def _commit_of(self, task_id):
        r = self.led.one("SELECT result FROM side_effects WHERE task_id=? AND key='part' AND status='done'", task_id)
        return r and r["result"]

    def state(self, gid, items=None) -> list[dict]:
        """계획의 목록에서 출발해 일마다 지금의 상태. 원장에서 매번 센다."""
        items = items if items is not None else self.plan(gid) or []
        last = {c["item"]: c for c in self._children(gid)}  # 같은 일을 다시 맡겼으면 마지막 것
        out = {}
        for i in items:
            c = last.get(i["id"])
            s = None if c is None else {"succeeded": "done", "waiting_approval": "asking", "cancelled": "stopped"}.get(c["state"], c["state"])
            out[i["id"]] = {**i, "criterion": i["done"], "task": c and c["id"], "reason": c and c["reason"], "error": c and c["last_error"], "resume_at": c and c["resume_at"],
                            "commit": c and self._commit_of(c["id"]) if s == "done" else None, "state": "limit" if s == "stopped" and c["resume_at"] else s}
        dead = ("failed", "stopped", "limit", "blocked")
        for i in _ordered(items):  # 앞의 일이 정해진 뒤에 뒤의 일을 본다
            me = out[i["id"]]
            if me["state"] is None:
                front = [out[a]["state"] for a in i["after"]]
                me["state"] = "blocked" if any(s in dead for s in front) else "ready" if all(s == "done" for s in front) else "waiting"
        return [out[i["id"]] for i in items]

    @staticmethod
    def tell(st) -> str:
        """무엇이 끝났고 무엇이 남았나."""
        left = [i for i in st if i["state"] != "done"]
        lines = [f"일 {len(st)}개 가운데 {len(st) - len(left)}개가 끝났습니다. 남은 일 {len(left)}개:"]
        for i in left:
            why = (i["error"] or i["reason"] or "").split("\n")[0][:200] if i["state"] in ("failed", "stopped", "limit") else ""
            lines.append(f"- {i['id']}: {WORD[i['state']]}" + (f" ({why})" if why else ""))
        return "\n".join(lines)

    # ───────────── 함께 하기 ─────────────

    def room(self, goal, running) -> bool:
        """일을 하나 더 시작해도 되나. 정한 수와 남은 메모리를 넘지 않되, 하나는 언제나 돈다(지금까지의 한 줄과 같다)."""
        if not running:
            return True
        mem = self.m._guard(goal["id"]).setting("sandbox_mem_mb", self.cfg.sandbox_mem_mb)
        return running < self.cfg.parts and self.cfg.free_mb() >= mem + RESERVE_MB

    async def work(self, gid):
        """앞의 일이 끝난 일부터 시작해, 더 시작할 것이 없을 때까지. 하나가 실패해도 그 일을 기다리는 일만 멈추고 나머지는 끝까지 간다."""
        goal, items = self.led.task(gid), self.plan(gid)
        with self.led.tx() as db:
            db.execute("UPDATE tasks SET step='work#0', updated_at=? WHERE id=?", (now(), gid))
        if goal["partial"]:  # 사람이 끝난 것만 모으라고 했다
            return
        told = self.led.one("SELECT data FROM events WHERE task_id=? AND kind='state' AND data LIKE ? ORDER BY seq DESC LIMIT 1", gid, '%"to": "queued"%')
        auto = json.loads(told["data"]).get("reason") == "auto_resume"
        # 이번에 한 번 더 해 볼 일. 사람이 재개했으면 멈춘 일과 실패한 일 모두, 시계가 재개했으면 때가 된 일만
        again = {i["id"] for i in self.state(gid, items) if i["state"] in ("stopped", "failed") and not auto or i["state"] == "limit" and not auto
                 or i["reason"] in ("merge_conflict", "server_restart", "goal_stopped", "policy_changed")}
        trouble = None  # 한 일을 시작하지 못해도 도는 일은 끝까지 간다. 까닭은 다 끝난 뒤에 알린다
        try:
            while True:
                running, clashed = [c["id"] for c in self._children(gid) if c["id"] in self.m.jobs], False
                for i in sorted(self.state(gid, items), key=lambda i: i["reason"] == "merge_conflict"):
                    if i["task"] in running or not self._startable(i, again, gid, items):
                        continue
                    if i["reason"] == "merge_conflict" and running:  # 부딪힌 일은 나머지가 다 끝난 결과 위에서 하나씩 다시 한다. 함께 하면 또 부딪힌다
                        continue
                    if not self.room(goal, len(running)):
                        break
                    if trouble:
                        continue
                    try:
                        if t := self._begin(goal, items, i, again, auto):
                            running.append(t)
                        else:
                            clashed = True
                            break  # 끝났던 일이 방금 끝나지 않은 일이 되었다. 이 목록은 낡았으므로 처음부터 다시 센다
                    except self.Stop as e:
                        trouble = e
                if not running:
                    if clashed and not trouble:  # 방금 부딪힌 일을 다시 맡길 차례다. 일마다 한 번뿐이라 끝없이 돌지 않는다
                        continue
                    break
                await asyncio.wait({self.m.jobs[t] for t in running if t in self.m.jobs}, timeout=2, return_when=asyncio.FIRST_COMPLETED)
        finally:
            await sandbox.uncut(self._stop_parts(gid))
        if trouble:
            raise trouble
        st = self.state(gid, items)
        if all(i["state"] == "done" for i in st):
            return
        if waits := [i["resume_at"] for i in st if i["state"] == "limit"]:  # 한도만 풀리면 스스로 이어간다. 그동안 프로젝트의 차례를 붙잡지 않는다
            raise self.Stop("usage_limit", self.tell(st), datetime.fromisoformat(min(waits)))
        raise self.Stop("goal_incomplete", self.tell(st))

    def _startable(self, i, again, gid, items) -> bool:
        if i["state"] == "ready":
            return True
        if i["state"] == "limit" and datetime.fromisoformat(i["resume_at"]) <= datetime.now(timezone.utc):
            return True
        if i["id"] not in again or i["state"] not in ("stopped", "failed", "limit"):
            return False
        done = {x["id"] for x in self.state(gid, items) if x["state"] == "done"}
        return set(i["after"]) <= done

    def _begin(self, goal, items, i, again, auto) -> str | None:
        """이 일을 시작하거나 이어간다. 시작한 작업의 ID. 앞의 일들이 서로 부딪혀 바탕을 만들 수 없으면 None."""
        again_too = i["id"] in again
        reason = "user_resume" if again_too and not auto else "auto_resume"
        again.discard(i["id"])
        if i["state"] in ("stopped", "limit"):
            child = self.led.task(i["task"])
            if child["state"] == "stopped":
                w, to = worker_of(child), worker_of(goal)
                with self.led.tx() as db:
                    self.led.transition(child["id"], "queued", ("stopped",), reason, db)
                    if w != to and (w.billing, to.billing) == ("plan", "plan"):
                        self.m._switch(db, child["id"], w, to, "목표를 맡은 워커를 따릅니다")
                self.m._spawn(child["id"])
                return child["id"]
        redo = i["reason"] == "merge_conflict"  # 다른 일과 부딪혔다. 나머지를 다 합친 결과 위에서 다시 한다
        keys = [x["id"] for x in self.state(goal["id"], items) if x["state"] == "done"] if redo else split.upstream(items, i["id"])
        if not redo and any(c["item"] in keys and c["reason"] == "merge_conflict" for c in self._children(goal["id"])):
            keys = [*keys, *(x["id"] for x in self.state(goal["id"], items) if x["state"] == "done" and x["id"] not in keys)]  # 앞의 일이 다른 일들 위에서 다시 만들어졌다. 그 바탕까지 함께 있어야 합쳐진다
        base, clash = self._combine(goal, items, keys)
        if clash:
            self._clash(goal, *clash)
            again.update({clash[0]} | ({i["id"]} if again_too else set()))
            return None
        text = f"{i['what']}\n\n바꿀 곳: {', '.join(i['paths'])}\n끝났다는 기준: {i['criterion']}"
        child = self.m._create(goal["target"], text, worker_of(self.led.task(goal["id"])), base, part=(goal["id"], i["id"]))
        self.led.event(goal["id"], "engine", "part_started", {"item": i["id"], "task": child, "again": bool(i["task"])}, "work")
        return child

    async def _stop_parts(self, gid):
        """목표가 멈추면 맡긴 일도 멈춘다. 정상으로 끝났으면 할 일이 없다."""
        for c in self._children(gid):
            await self.m._halt(c["id"])
        for c in self._children(gid):
            if c["state"] in ACTIVE:
                with self.led.tx() as db:
                    self.led.transition(c["id"], "stopped", ACTIVE, "goal_stopped", db)
                    self.led.void_pending(db, c["id"], why="goal_stopped")

    def follow(self, db, gid, to, frm, reason):
        """목표의 멈춤과 취소를 맡긴 일에도 같은 트랜잭션으로 적는다."""
        for c in self._children(gid):
            if c["state"] in frm:
                self.led.transition(c["id"], to, frm, reason, db)
                self.led.void_pending(db, c["id"], why="cancelled" if to == "cancelled" else "paused")

    # ───────────── 모으기 ─────────────

    def _combine(self, goal, items, keys) -> tuple[str | None, tuple | None]:
        """끝난 일들을 시작 커밋 위에 차례로 합친 커밋. 같은 입력이면 언제나 같은 SHA다. 부딪히면 (None, (일, 경로들))."""
        done = [c for c in self._children(goal["id"]) if c["item"] in keys and c["state"] == "succeeded"]  # 먼저 시작한 일부터. 바탕이 된 일이 항상 앞선다
        if missing := set(keys) - {c["item"] for c in done}:
            raise self.Stop("goal_incomplete", f"끝나지 않은 일은 합칠 수 없습니다: {', '.join(sorted(missing))}")
        repo, tree = self._repo(goal), gitops.tree_of(self._repo(goal), goal["base_commit"])
        if not done:
            return goal["base_commit"], None
        for c in done:
            commit = self._part(repo, c)
            try:
                tree, bad = gitops.merge3(repo, gitops.tree_of(repo, c["base_commit"]), tree, gitops.tree_of(repo, commit))
            except gitops.GitError as e:  # 파일과 폴더가 같은 이름을 다투는 경우
                bad = [str(e)[:200]]
            if bad:
                return None, (c["item"], c["id"], bad)
        message = f"hn: 나눠 맡은 일 {len(done)}개를 합침\n\nHN-Goal: {goal['id']}\n" + "\n".join(f"HN-Part: {c['item']} {c['id']}" for c in done)
        return gitops.commit_tree(repo, tree, goal["base_commit"], message, goal["created_at"][:19] + "+00:00"), None

    def _part(self, repo, child) -> str:
        """맡은 일의 결과 커밋. 원장에 적은 것과 저장소의 것이 다르면 쓰지 않는다."""
        commit, ref = self._commit_of(child["id"]), gitops.ref_sha(repo, f"refs/hn-parts/{child['id']}")
        if commit is None or ref != commit:
            raise self.Stop("git_mismatch", f"일 {child['item']}의 결과가 기록과 다릅니다(원장 {str(commit)[:12]}, 실제 {(ref or '없음')[:12]}). 합치지 않습니다")
        return commit

    def _clash(self, goal, item, child, paths):
        """부딪힌 일은 합쳐지지 못했으므로 끝난 일이 아니다. 한 번은 스스로 다시 맡기고, 또 부딪히면 사람에게 묻는다."""
        n = sum(json.loads(e["data"])["item"] == item for e in self.led.all("SELECT data FROM events WHERE task_id=? AND kind='merge_conflict'", goal["id"]))
        with self.led.tx() as db:
            self.led.transition(child, "failed", ("succeeded",), "merge_conflict", db, detail=", ".join(paths)[:500])
            db.execute("UPDATE tasks SET last_error=? WHERE id=?", (f"merge_conflict: 다른 일과 같은 곳을 다르게 바꿨습니다: {', '.join(paths)[:500]}", child))
            self.led._event(db, goal["id"], "engine", "merge_conflict", {"item": item, "task": child, "paths": paths[:20]}, "merge")
        if n >= 1:
            raise self.Stop("goal_incomplete", f"일 {item}이(가) 다시 해도 다른 일과 부딪힙니다: {', '.join(paths)[:300]}")

    def merge(self, gid) -> dict:
        """끝난 일을 합쳐 목표의 작업 폴더를 그 내용으로 바꾼다. 이 뒤로는 재검증 작업과 같은 길(시험, 정책, 검토, 최종 승인)을 간다."""
        goal, items = self.led.task(gid), self.plan(gid)
        self.m._guard(gid)
        st = self.state(gid, items)
        done = [i["id"] for i in st if i["state"] == "done"]
        if len(done) < len(st) and not goal["partial"]:  # 합치다가 부딪혀 멈췄던 목표를 재개했다. 남은 일부터 다시 한다. 못 하면 work가 까닭과 함께 멈춘다
            return {"next": "work", "why": self.tell(st)}
        if not done:  # 끝난 것만 모으려 했는데 정책이 바뀌어 끝난 일이 하나도 남지 않았다. 남은 일을 하는 데로 돌아간다
            with self.led.tx() as db:
                db.execute("UPDATE tasks SET partial=0, updated_at=? WHERE id=?", (now(), gid))
            return {"next": "work", "why": self.tell(st)}
        commit, clash = self._combine(goal, items, done)
        if clash:
            self._clash(goal, *clash)
            return {"next": "work", "why": f"일 {clash[0]}이(가) 부딪혀 다시 맡김"}
        repo, wt = self._repo(goal), self.m.worktree(gid)
        if goal["origin"] != commit:
            with self.led.tx() as db:
                db.execute("UPDATE tasks SET origin=?, updated_at=? WHERE id=?", (commit, now(), gid))
                self.led._event(db, gid, "engine", "merged", {"commit": commit, "items": done, "left": [i["id"] for i in st if i["state"] != "done"]}, "merge")
        self.m.crashpoint("after_merge")
        gitops.remove_worktree(repo, wt)  # 목표의 워커는 아직 아무것도 쓰지 않았다
        gitops.add_worktree(repo, wt, commit)
        return {"next": "test", "why": f"일 {len(done)}개를 합침"}

    def left_checks(self, goal) -> list[str]:
        """사람이 끝난 것만 모으라고 했을 때 돌리지 않을 시험: 빠진 일만 확인하는 것. 끝난 일도 쓰는 시험은 뺄 수 없다."""
        if self.cfg.target(goal["target"])["check_cmd"] is None:
            return []
        st = self.state(goal["id"])
        used = {c for i in st if i["state"] == "done" for c in i["check"]}
        return sorted({c for i in st if i["state"] != "done" for c in i["check"]} - used)

    def account(self, gid, tree) -> dict | None:
        """맡긴 일마다 그 결과가 합쳐졌고, 그 일이 바꾼 파일이 이 결과물에서도 바뀐 채인가. 계획의 목록에서 출발해 원장과 Git으로 하나씩 확인한다.
        합친 뒤에 다시 고친 파일은 내용까지 같다고 할 수 없으므로 later에 따로 적는다. 나누지 않은 작업이면 None."""
        items = self.plan(gid)
        if items is None:
            return self._carried(gid, tree)
        goal, st = self.led.task(gid), self.state(gid, items)
        repo, done = self._repo(goal), [i["id"] for i in st if i["state"] == "done"]
        commit, clash = self._combine(goal, items, done)
        if (clash or commit != goal["origin"]) and any(i["reason"] == "policy_changed" for i in st):
            raise self.Fail("unapproved_change", "합친 뒤에 정책이 바뀌어, 자동으로 허용했던 쓰기가 더는 허용되지 않습니다. 목표를 새로 시작하세요")
        if clash or commit != goal["origin"]:
            raise self.Stop("git_mismatch", "합친 결과가 끝난 일들의 결과와 다릅니다. 확정하지 않습니다")
        now_, out = set(gitops.changed_paths(repo, goal["base_commit"], tree)), []
        later = set(gitops.changed_paths(repo, commit, tree))
        for i in st:
            row = {k: i[k] for k in ("id", "what", "criterion", "state", "task", "commit", "after")} | {"files": []}
            if i["state"] == "done":
                c = self.led.task(i["task"])
                row["files"] = gitops.changed_paths(repo, c["base_commit"], i["commit"])
                row["alone"] = json.loads(self.led.one("SELECT result FROM step_runs WHERE task_id=? AND step='test' AND status='done' ORDER BY round DESC LIMIT 1", c["id"])["result"])["passed"]
                if not row["files"] or set(row["files"]) - now_:  # 합친 뒤 고치다가 이 일의 변경을 되돌렸다
                    row["state"] = "lost"
                row["later"] = sorted(later & set(row["files"]))
            out.append(row)
        left = [i["id"] for i in out if i["state"] != "done"]
        if left and not goal["partial"]:
            raise self.Stop("goal_incomplete", self.tell([{**s, "state": o["state"]} for s, o in zip(st, out)]))
        return {"items": out, "left": left, "done": len(out) - len(left)}

    def _carried(self, task_id, tree) -> dict | None:
        """나눠 한 목표를 다시 검증하는 작업은 그 목표의 목록을 이어받는다. 다시 검증했다고 빠진 일이 채워지지는 않는다."""
        task = self.led.task(task_id)
        old = task["verify_of"] and self.led.one("SELECT summary, input_hash FROM approvals WHERE task_id=? AND kind='final' AND COALESCE(step,'')<>'split' AND state='approved' "
                                                 "ORDER BY decided_at DESC LIMIT 1", task["verify_of"])
        goal = json.loads(old["summary"]).get("goal") if old else None
        if goal is None:
            return None
        repo = self._repo(task)
        now_, later = (set(gitops.changed_paths(repo, x, tree)) for x in (task["base_commit"], old["input_hash"]))
        out = [{**i, "state": "lost" if i["state"] == "done" and set(i["files"]) - now_ else i["state"], "later": sorted(set(i.get("later", ())) | later & set(i["files"]))} for i in goal["items"]]
        left = [i["id"] for i in out if i["state"] != "done"]
        return {"items": out, "left": left, "done": len(out) - len(left)}

    def policy_changed(self, db, gid, dead) -> list[str]:
        """정책이 바뀌어, 끝난 일이 쓰던 허용이 더는 맞지 않으면 그 일은 끝난 것이 아니다. 새 정책으로 다시 맡긴다."""
        out = []
        for c in db.execute("SELECT id, item FROM tasks WHERE goal_id=? AND state='succeeded'", (gid,)).fetchall():
            bad = [a["id"] for a in db.execute("SELECT id, subject, reason FROM approvals WHERE task_id=? AND kind='tool' AND state='approved'", (c["id"],)).fetchall() if dead(a)]
            for a in bad:
                db.execute("UPDATE approvals SET state='void', reason='policy_changed', decided_at=? WHERE id=?", (now(), a))
            if bad:
                self.led.transition(c["id"], "failed", ("succeeded",), "policy_changed", db)
                db.execute("UPDATE tasks SET last_error=? WHERE id=?", ("policy_changed: 이 일이 쓰던 허용이 새 정책에서는 맞지 않습니다", c["id"]))
                out += bad
        return out

    # ───────────── 화면에 보일 것 ─────────────

    def view(self, task) -> dict | None:
        """목표면 일마다의 상태, 나눠 맡은 일이면 어느 목표의 무엇인지."""
        if task["goal_id"]:
            goal = self.led.task(task["goal_id"])
            return {"goal": goal["id"], "item": task["item"], "prompt": goal["prompt"]}
        try:
            items = self.plan(task["id"])
        except self.Stop as e:
            return {"items": [], "partial": bool(task["partial"]), "problem": e.detail}
        if items is None:
            return None
        keep = ("id", "what", "criterion", "paths", "after", "task", "state", "reason", "resume_at", "commit")
        return {"items": [{k: i[k] for k in keep} | {"word": WORD[i["state"]]} for i in self.state(task["id"], items)], "partial": bool(task["partial"]), "problem": None}


def _ordered(items) -> list[dict]:
    """기다리는 일이 언제나 뒤에 오는 순서."""
    out, seen = [], set()
    while len(out) < len(items):
        out += (new := [i for i in items if i["id"] not in seen and set(i["after"]) <= seen])
        seen |= {i["id"] for i in new}
        if not new:
            raise ValueError("순환하는 계획")  # 승인 전에 걸러지므로 여기 오지 않는다
    return out
