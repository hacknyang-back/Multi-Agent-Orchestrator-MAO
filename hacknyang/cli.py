"""hnctl — 공개 API만 호출하는 얇은 CLI."""
import argparse
import builtins
import getpass
import hmac
import json
import secrets
import sys
from datetime import datetime

import httpx
from websockets.exceptions import ConnectionClosed
from websockets.sync.client import connect

from .config import Config
from .runners.policy import hidden
from .webauth import CODE_TTL, sign
from .workers import WORKERS, NotReady, write_private


def print(*args, **kw):  # noqa: A001 — 이 모듈의 모든 출력이 거치는 단일 관문
    """에이전트·대상 코드에서 온 문자열이 터미널 제어 시퀀스로 해석되지 않게 눈에 보이는 형태로 바꾼다."""
    builtins.print(*["".join(f"\\x{ord(c):02x}" if c not in "\n\t" and hidden(c) else c for c in str(a)) for a in args], **kw)


def line(value) -> str:
    """한 줄로 보여야 하는 값(경로·사유·오류·이벤트 본문)의 줄바꿈을 보이는 문자로 바꿔 화면 위조를 막는다."""
    return str(value).replace("\\", "\\\\").replace("\n", "\\n").replace("\r", "\\r").replace("\t", "\\t")


NEXT = {
    "queued": "실행 순서를 기다리는 중입니다. hnctl watch 로 진행을 볼 수 있습니다",
    "running": "실행 중입니다. hnctl watch 로 진행을 볼 수 있습니다",
    "stopped": "멈춰 있습니다. hnctl resume <task-id> 로 이어가거나 hnctl cancel 로 끝내세요",
    "succeeded": "완료되었습니다. 연습 저장소의 브랜치와 태그를 확인하세요",
    "cancelled": "종료된 작업입니다. 다시 하려면 새로 start 하세요",
    "failed": "실패로 끝났습니다. 마지막 오류를 확인하고 새로 start 하세요",
}


VERDICT = {"pass": "통과", "changes": "변경 필요", "unknown": "미확인"}


def show_reviews(reviews):
    for r in reviews:
        print(f"    {r['title']}: {VERDICT[r['verdict']]} — {line(r['summary'])}")
        for f in r["findings"]:
            where = f"{f['path']}:{f['line']}" if f["line"] else f["path"]
            print(f"      [{f['severity']}] {line(where)}{'' if f['located'] else ' (없는 위치)'} {line(f['note'])}")
        for u in r["unverified"]:
            print(f"      확인 못 함: {line(u)}")


WORD = {"allow": "허용", "deny": "거부", "ask": "승인 필요", "advise": "안내"}


def show_basis(j, pad="    "):
    """판정의 근거와 다음 행동. 예상 판정과 실제 판정이 같은 모양이다."""
    print(f"{pad}규칙 {j['rule']} v{j['version']}: {line(j['reason'])}")
    if j.get("next"):
        print(f"{pad}다음 행동: {line(j['next'])}")


def show_finding(f, pad="    "):
    print(f"{pad}{line(f['path'])}:{f['line']} {line(f['found'])}" + (f" → {line(f['use'])}" if f["use"] else "")
          + f" [{WORD[f['effect']]}] {line(f['reason'])} (규칙 {f['rule']} v{f['version']})")


def brief(value) -> str:
    return "없음" if value is None else line(json.dumps(value, ensure_ascii=False))[:200]


def show_changes(rows):
    for c in rows:
        print(f"  {line(c['what'])}: {brief(c['from'])} → {brief(c['to'])}")


def show_policy(o):
    if o["error"]:
        print(f"적용된 정책을 쓸 수 없습니다: {line(o['error'])}")
    elif o["history"]:
        print(f"적용된 정책: {o['history'][0]['version']} (기록 {o['history'][0]['n']})")
    d = o["draft"]
    if d["error"]:
        print(f"policy.toml 오류: {line(d['error'])}")
    elif d["changes"]:
        print("policy.toml에 적용하지 않은 변경이 있습니다(hnctl policy apply):")
        show_changes(d["changes"])
    else:
        print("policy.toml은 적용된 정책과 같습니다")


def policy_command(a, c):
    """hnctl policy …"""
    if a.sub == "explain":
        text = open(a.content_file, encoding="utf-8").read() if a.content_file else None
        return c.post("/policy/explain", json={"target": a.target, "path": a.path, "text": text})
    if a.sub == "show" and a.target:
        return c.get(f"/policy/projects/{a.target}")
    if a.sub == "apply":
        return c.post("/policy/apply")
    if a.sub == "rollback":
        return c.post("/policy/rollback", json={"n": a.n})
    return c.get("/policy")


def show_policy_result(a, body) -> int:
    if a.sub == "explain":
        print(f"예상 판정: {WORD[body['verdict']]} — {line(body['path'] or a.path)}  (정책 {line(body['policy']['version'])}, {body['policy']['hash'][:12]})")
        show_basis(body)
        for f in body["findings"]:
            show_finding(f)
        for note in body["advice"]:
            print(f"    안내: {line(note)}")
        for m in body["manual"]:
            print(f"    사람이 확인: {line(m['title'])} — {line(m['next'])} (규칙 {m['rule']})")
    elif a.sub == "show" and a.target:
        print(f"{a.target}: 정책 {line(body['version'])}, 유효 해시 {body['hash'][:12]}")
        for key, name in (("runtime", "공통 실행 기반"), ("design_system", "공통 디자인")):
            d = body["adoption"][key]
            print(f"  {name}: " + (f"{'채택' if d['adopted'] else '채택 안 함'} ({line(d['decided_by'])}, {d['on']})" if d else "결정 기록 없음"))
        print("  설정: " + ", ".join(f"{k}={v}" for k, v in body["settings"].items()))
        for r in body["rules"]:
            print(f"  [{WORD[r['effect']]}] {r['id']} v{r['version']} {line(r['title'])} ({r['layer']}): {line(' '.join(r.get('paths') or r.get('files') or []))}")
            if e := r.get("exception"):
                print(f"        예외: {line(e['reason'])} — 승인 {line(e['approved_by'])}, {e['expires']}까지")
        for e in body["expired"]:
            print(f"  만료된 예외(적용 안 함): {e.get('rule') or e.get('setting')}, {e['expires']}까지였음")
    elif a.sub == "history":
        for h in body["history"]:
            print(f"{h['n']:>3}  {line(h['version']):<20} {h['sha256'][:12]}  {h['action']:<12} {h['created_at']}")
    else:
        if a.sub in ("apply", "rollback"):
            print(f"적용했습니다. 이전 정책으로 시작한 작업은 다음 변경 전에 멈추고, 재개하면 새 정책으로 다시 확인합니다.")
        show_policy(body)
        return 1 if a.sub == "check" and (body["draft"]["error"] or body["error"]) else 0
    return 0


def show_judge(j, pad="    "):
    """통합 판정의 이유와, 재현 시험으로 확인한 지적."""
    print(f"{pad}통합 판정: {line(j['why'])} (재작업 {j['used']}/{j['limit']}회)")
    for f in j["findings"]:
        if p := f.get("probe"):
            word = {"confirmed": "문제가 재현됨", "refuted": "재현되지 않음", "invalid": "재현 시험을 쓸 수 없음"}[p["outcome"]]
            print(f"{pad}  {line(f['path'])}:{f['line']} {word}")


def clock(iso) -> str:
    return datetime.fromisoformat(iso).astimezone().strftime("%m-%d %H:%M")


def show_workers(rows):
    for w in rows:
        state = "쓸 수 있음" if w["ready"] else f"준비 안 됨: {line(w['problem'])}"
        if w["limit"]:
            state = f"한도 대기: {line(w['limit']['detail'])}" + (f", {clock(w['limit']['until'])}에 풀림" if w["limit"]["until"] else ", 풀리는 시각 모름")
        print(f"{w['key']:<11} {w['title']}" + (f" ({w['model']})" if w["model"] else "") + f"\n    {state}")


def login(a, cfg) -> int:
    """구독 로그인. 서버를 거치지 않고 이 컴퓨터의 0600 파일에만 저장한다."""
    from .chatgpt import Login, SignInFailed, sign_in
    chatgpt = Login(cfg.chatgpt_login)
    try:
        if a.cmd == "logout":
            if a.worker == "claude":
                cfg.claude_token.unlink(missing_ok=True)
                print("저장한 토큰을 지웠습니다. 토큰 자체를 해지하려면 claude.ai의 설정에서 하세요")
            else:
                print("로그아웃했습니다" if chatgpt.sign_out() else "이 컴퓨터의 토큰은 지웠지만 해지를 확인하지 못했습니다. ChatGPT 설정에서 HackNyang MAO의 연결을 끊으세요")
        elif a.worker == "claude":
            print("다른 터미널에서 `claude setup-token`을 실행해 로그인하고, 나온 토큰을 여기에 붙여 넣으세요(화면에 보이지 않습니다).")
            token = getpass.getpass("토큰: ").strip()
            if not token.startswith("sk-ant-oat"):
                print("구독 토큰이 아닙니다(sk-ant-oat로 시작해야 합니다). API 키는 유료로 청구되므로 받지 않습니다", file=sys.stderr)
                return 1
            write_private(cfg.claude_token, token)
            print(f"저장했습니다: {cfg.claude_token}")
        else:
            def say(url, port):
                print(f"이 주소를 브라우저에서 열어 로그인하세요. 다른 컴퓨터의 브라우저라면 먼저 `ssh -L {port}:127.0.0.1:{port} <이 컴퓨터>`로 연결하세요.\n\n{url}\n")
            who = sign_in(chatgpt, say)
            print(f"로그인했습니다{': ' + line(who['email']) if who.get('email') else ''}")
        if a.cmd == "login":
            print("계정 설정에서 유료 추가 사용량(크레딧)이 꺼져 있는지도 확인하세요: " + ("claude.ai 설정의 사용량" if a.worker == "claude" else "chatgpt.com/settings/usage"))
        return 0
    except (NotReady, SignInFailed, OSError, httpx.HTTPError) as e:
        print(f"끝내지 못했습니다: {line(e)}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 1


def lost(u) -> str:
    return f" + 미확인 {u['tokens_unknown']}회분" if u["tokens_unknown"] else ""


def show_goal(g):
    if "goal" in g:
        return print(f"나눠 맡은 일 : {g['item']} (목표 작업 {g['goal']})")
    if g["problem"]:
        return print(f"나눈 일     : 읽을 수 없음: {line(g['problem'])}")
    left = [i for i in g["items"] if i["state"] != "done"]
    print(f"나눈 일     : {len(g['items'])}개 가운데 {len(g['items']) - len(left)}개 끝남" + (", 끝난 것만 모으는 중" if g["partial"] and left else ""))
    for i in g["items"]:
        print(f"  {i['id']:<14} {i['word']}{'' if not i['after'] else ' (먼저: ' + ', '.join(i['after']) + ')'}  {line(i['what'])[:80]}" + (f"  [{i['task']}]" if i["task"] else ""))


def show_plan(p):
    for i in p["items"]:
        print(f"    [{i['id']}] {line(i['what'])}\n        바꿀 곳: {', '.join(map(line, i['paths']))}\n        끝났다는 기준: {line(i['done'])}"
              + (f"\n        먼저 끝나야 하는 일: {', '.join(i['after'])}" if i["after"] else "") + (f"\n        확인할 시험: {', '.join(map(line, i['check']))}" if i["check"] else ""))
    print(f"    함께 돌리는 수: {p['together']}개까지")
    for n in p["notes"]:
        print(f"    주의: {line(n)}")


def show_task(t):
    kind = {"stub": ", 시험용 대역"}.get(t["mode"], "")
    print(f"작업 ID     : {t['id']}  (대상 {t['target']}, {t['worker_title']}{kind}, 시도 {t['attempt']})")
    print(f"상태        : {t['state']}" + (f"  — 이유: {line(t['reason'])}" if t["reason"] else ""))
    if t["resume_at"]:
        print(f"자동 재개   : {clock(t['resume_at'])}. 끄려면 hnctl pause {t['id']}")
    print(f"현재 단계   : {t['step'] or '-'}   (마지막 seq {t['last_seq']})")
    if t["policy_version"]:
        print(f"정책        : {line(t['policy_version'])} ({t['policy_hash'][:12]})"
              + ("" if t["policy_current"] or t["state"] in ("succeeded", "cancelled", "failed") else "  — 그 뒤 정책이 바뀌었습니다. 다음 변경 전에 다시 확인합니다"))
    pending = t["pending_approvals"]
    if pending:
        p = pending[0]
        what = "도구 승인" if p["kind"] == "tool" else "나눈 계획 승인" if p["step"] == "split" else "최종 승인"
        print(f"대기 이유   : {what} — {line(p['subject'])}")
        print(f"다음 행동   : hnctl approvals {t['id']} 로 내용을 보고 hnctl approve|deny {p['id']}")
    else:
        print(f"다음 행동   : {NEXT.get(t['state'], '-')}")
    if g := t["goal"]:
        show_goal(g)
    if t["last_error"] and t["state"] in ("stopped", "failed", "cancelled"):
        print(f"마지막 오류 : {line(t['last_error'])}")
    for s in t["steps"]:
        if s["step"] == "plan" and s["result"]:
            p = s["result"]
            print(f"재작업 {p['used']}/{p['limit']}  : {line(p['why'])} (추가 호출 {p['extra_calls']}회, 설계는 재사용)")
    u = t["usage"]
    cost = "없음(구독)" if u["sources"] == ["plan"] else "미확인" if u["cost_usd"] is None else f"{u['cost_usd']:.4f} USD(추정)"
    if u["cost_unknown"] and u["cost_usd"] is not None:
        cost += " + 미확인분(중단된 호출)"
    mock = " ※모의 수치" if {"mock", "stub"} & set(u["sources"]) else ""
    print(f"사용량      : 호출 {u['calls']}회, 토큰 {u['tokens'] or '미확인'}{lost(u) if u['tokens'] else ''}, 비용 {cost}{mock}")
    for step, r in u["by_step"].items():
        print(f"  {step:<12}: {t['metrics']['role_s'].get(step, 0)}초, 호출 {r['calls']}회, 토큰 {r['tokens'] or '미확인'}{lost(r) if r['tokens'] else ''}")
    if len(u["by_worker"]) > 1:
        for key, r in u["by_worker"].items():
            print(f"  {WORKERS[key].title if key in WORKERS else key}: 호출 {r['calls']}회, 토큰 {r['tokens'] or '미확인'}{lost(r) if r['tokens'] else ''}")
    if b := t["budget"]:
        for s in b["scopes"]:
            print(f"예산({s['scope']}) : {s['limit_usd']:.2f} USD 중 {s['spent_usd']:.4f} 사용, {s['reserved_usd']:.2f} 예약" + ("  ※경보점 초과" if s["alert"] else ""))
        for c in b["unknown"]:
            print(f"비용 확인   : {c['step']} 호출의 비용을 받지 못했습니다. hnctl settle {c['id']} --usd <금액>")
    m = t["metrics"]
    print(f"시간        : 경과 {m['elapsed_s']}초 = 실행 {m['active_s']} + 승인 대기 {m['approval_wait_s']} + 멈춤 {m['stopped_s']} + 한도 대기 {m['limit_wait_s']} + 순서 대기 {m['queued_s']}, "
          f"재작업 {m['reworks']}회, 사람의 개입 {m['interventions_total']}회")
    for s in t["side_effects"]:
        print(f"외부 변경   : {s['key']} {s['status']} {line(s['result'] or '')}")


def show_notice(n):
    print(f"새 판으로 바뀌면서 원장의 모양이 바뀌었습니다(v{n['from']} → v{n['to']}). 옛 판으로는 이 자료를 열 수 없습니다.\n"
          f"바꾸기 전의 사본: {n['backup']}\n이 알림은 한 번만 보입니다.\n")


def show_board(b):
    """웹 첫 화면과 같은 자료(/board)를 같은 순서로 보여 준다."""
    todo = [(t, a) for t in b["open"] for a in t["asks"]]
    print(f"결정할 일 {len(todo)}건" + ("" if todo else " — 승인 요청, 멈춘 작업, 비용 확인, 원격 빌드 승인이 없습니다"))
    for t, a in todo:
        tid, rid = t["id"], a.get("id")
        what, how = {
            "split": lambda: ("나눈 계획 승인", f"hnctl approvals {tid}"),
            "tool": lambda: (f"파일 쓰기 승인: {a['subject']}", f"hnctl approvals {tid}"), "final": lambda: ("결과 확정", f"hnctl approvals {tid}"),
            "stopped": lambda: (f"멈춤: {a['reason']}", f"hnctl status {tid}"), "cost": lambda: (f"비용 확인: {a['step']} 호출", f"hnctl settle {rid} --usd <금액>"),
            "remote_planned": lambda: ("원격 빌드 승인", f"hnctl remote list {tid}"), "remote_unknown": lambda: ("원격 실행 확인", f"hnctl remote check {rid}")}[a["kind"]]()
        print(f"  {line(what)}  [{t['target']}] {line(t['prompt'])[:60]}\n      {how}")
    if b["open"]:
        print("프로젝트별")
        for name in sorted({t["target"] for t in b["open"]}):
            mine = [t for t in b["open"] if t["target"] == name]
            n = {"결정할 일": sum(len(t["asks"]) for t in mine), "진행 중": sum(t["state"] == "running" for t in mine),
                 "순서 대기": sum(t["state"] == "queued" for t in mine), "한도 대기": sum(bool(t["resume_at"]) for t in mine)}
            print(f"  {line(name)}: " + (", ".join(f"{k} {v}건" for k, v in n.items() if v) or "다음 단계 준비 중"))
    for title, rows in (("진행 중과 순서 대기", [t for t in b["open"] if t["state"] in ("queued", "running")]),
                        ("한도가 풀리면 이어갈 작업", [t for t in b["open"] if t["resume_at"]]), ("최근 끝난 작업", b["recent"])):
        if rows:
            print(title)
        for t in rows:
            print(f"  {t['id']}  {clock(t['resume_at']) if t['resume_at'] else t['state']:<10} {t['step'] or '-':<16} [{t['target']}] {line(t['prompt'])[:60]}")


MARK = {"pass": "통과", "fail": "실패", "unverified": "미검증", "changed": "평가 후 변경"}


def show_evidence(e):
    print(f"릴리스 준비 : {'완료' if e['ready'] else '안 됨'} — {line(e['note'])}")
    if e["verified_by"]:
        print(f"다시 검증   : 작업 {e['verified_by']}에서 지금 내용을 새로 검증했습니다")
    for i in e["items"]:
        print(f"  [{MARK[i['status']]}] {i['title']}{'' if i['required'] else ' (필수 아님)'}: {line(i['note'])}")
        if i.get("original") is not None:
            print(f"      원문 해시 {'일치' if i['original'] else '다름'}, 내용 검증 {'통과' if i['content'] else '실패'}")
    if e["path"]:
        print(f"증거 폴더   : {e['path']}")


REMOTE = {"planned": "승인 대기(아직 보내지 않음)", "checking": "보내기 전 확인 중", "sending": "보냄, 외부 실행을 찾는 중", "running": "원격에서 실행 중",
          "cancel_requested": "취소 요청함(원격 확인 전)", "collecting": "결과 확인 중", "unknown": "미확인(다시 보내지 않음)", "passed": "통과", "failed": "실패",
          "rejected": "결과를 받아들이지 않음", "refused": "보내지 않음", "cancelled": "취소됨", "abandoned": "사람이 닫음"}


def show_remote(r):
    c, e = r["contract"], r["result"]
    print(f"[{REMOTE[r['state']]}] {r['id']}" + {"mock": "  ※모의(외부 호출 없음)", "stub": "  ※시험용 대역"}.get(r["mode"], "") + (f" — {line(r['detail'] or r['reason'])}" if r["detail"] or r["reason"] else ""))
    print(f"    대상: {c['repo']}, 커밋 {c['commit'][:12]}, {c['workflow']['path']}@{c['workflow']['ref']}, 프로필 {c['profile']}, 시도 {c['attempt']}")
    if r["state"] == "planned":
        print(f"    보낼 것: {', '.join(r['sends'])}")
        print(f"    보내지 않는 것: {', '.join(r['never'])}")
        print(f"    자원: {r['resources']}")
        print(f"    권한: {r['permissions']}")
        print(f"    다음 행동: hnctl remote approve {r['id']} 또는 hnctl remote cancel {r['id']}")
    if r["external_id"]:
        print(f"    외부 실행: {r['external_id']} (시도 {r['external_attempt']}), 상태 {line(r['external_status'])}, 결론 {line(r['conclusion'] or '-')}")
    if r["state"] == "unknown":
        print(f"    다음 행동: hnctl remote check {r['id']} 로 다시 찾거나, 저장소에서 직접 확인한 뒤 hnctl remote abandon {r['id']}")
    if e:
        print(f"    러너: {line(e['runner']['os'])}, dotnet {line(e['runner']['dotnet'])}. 빌드 {e['build_exit']}, 시험 {'-' if e['test_exit'] is None else e['test_exit']}, 미서명")
        for f in e["files"]:
            print(f"      {line(f['name'])} {f['size']}바이트 sha256 {f['sha256'][:16]}")


def show_approval(a):
    s = a["summary"]
    print(f"[{a['state']}] {a['id']}  {'도구' if a['kind'] == 'tool' else '계획' if a['step'] == 'split' else '최종'} 승인 · {line(a['subject'])}")
    if a["kind"] == "tool":
        print(f"    {s.get('tool')} {s.get('lines')}줄 {s.get('bytes')}바이트 · 만료 {a['expires_at']}")
        if p := s.get("policy"):
            show_basis(p)
            for f in p["notes"]:
                show_finding(f)
            for note in p["advice"]:
                print(f"    안내: {line(note)}")
        print("    " + (s.get("preview") or "").rstrip().replace("\n", "\n    "))
        if s.get("truncated"):
            print("    (내용이 길어 앞부분만 표시)")
    elif a["step"] == "split":
        show_plan(s["plan"])
        for u in s["unverified"]:
            print(f"    미검증: {line(u)}")
    else:
        print(f"    변경 파일: {', '.join(line(f) for f in s['files'])}")
        print(f"    시험: {'통과' if s['test']['passed'] else '실패'} ({s['test']['mode']}) · 결과물 {s['tree'][:12]}")
        if g := s.get("goal"):
            print(f"    나눈 일: {len(g['items'])}개 가운데 {g['done']}개" + (f". 빠진 일: {', '.join(g['left'])}" if g["left"] else ""))
        for w in s.get("warnings", []):
            print(f"    주의: {line(w)}")
        if s.get("judge"):
            show_judge(s["judge"])
        show_reviews(s.get("reviews", []))
        for m in s.get("policy", {}).get("manual", []):
            print(f"    사람이 확인: {line(m['title'])} ({line(', '.join(m['paths']))}) — {line(m['next'])} (규칙 {m['rule']})")
        for u in s["unverified"]:
            print(f"    미검증: {line(u)}")
        print("    " + s["diff"].rstrip().replace("\n", "\n    "))
    if a["reason"]:
        print(f"    사유: {line(a['reason'])}")


def show_event(e):
    d = e["data"]
    text = d.get("text") or d.get("result") or d.get("error") or \
        " ".join(f"{k}={v}" for k, v in d.items() if k not in ("summary", "output", "diff", "message") and v is not None)
    print(f"{e['seq']:>4} a{e['attempt']} {e['source']:<6} {e['step'] or '-':<9} {e['kind']:<24} {line(text)[:160]}", flush=True)


def verify_server(base, token):
    """토큰을 보내기 전에, 이 포트의 상대가 같은 토큰을 아는 우리 서버인지 확인한다."""
    nonce = secrets.token_hex(16)
    try:
        proof = httpx.get(f"http://{base}/identity", params={"nonce": nonce}, timeout=10).json()["proof"]
    except httpx.ConnectError:
        raise
    except Exception:
        proof = ""
    return hmac.compare_digest(str(proof).encode(), sign(token, "identity", f"{nonce}:{base.rpartition(':')[2]}").encode())


def main(argv=None):
    ap = argparse.ArgumentParser(prog="hnctl", description="HackNyang MAO 조작 도구")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("board", help="지금 결정할 일과 진행 중인 작업")
    p = sub.add_parser("start", help="작업 시작")
    p.add_argument("--target", required=True)
    p.add_argument("--task", required=True)
    p.add_argument("--worker", choices=WORKERS, help="맡길 워커. 적지 않으면 모의 워커")
    p.add_argument("--live", action="store_true", help="유료 API 사용 확인(서버 HN_LIVE=1도 필요). 구독 워커에는 필요 없음")
    p.add_argument("--one-line", action="store_true", help="일을 나누지 않고 한 줄로만 하기")
    sub.add_parser("workers", help="쓸 수 있는 워커와 구독 한도")
    for name, help_ in [("login", "구독 로그인"), ("logout", "저장한 구독 로그인 지우기")]:
        sub.add_parser(name, help=help_).add_argument("worker", choices=("claude", "codex"))
    for name, help_ in [("status", "상태"), ("pause", "일시 중단"), ("cancel", "취소(재개 불가)"), ("clean", "실패한 작업이 남긴 작업 폴더 지우기(기록은 그대로)")]:
        sub.add_parser(name, help=help_).add_argument("task_id")
    p = sub.add_parser("approvals", help="승인 요청 목록")
    p.add_argument("task_id")
    p.add_argument("--all", action="store_true")
    p = sub.add_parser("resume", help="중단된 작업 재개")
    p.add_argument("task_id")
    p.add_argument("--worker", choices=WORKERS, help="다른 구독 워커에게 이어받게 하기")
    p.add_argument("--live", action="store_true")
    p.add_argument("--partial", action="store_true", help="나눈 일 가운데 끝난 것만 모아 확인받기. 남은 일은 결과에 그대로 적힌다")
    p = sub.add_parser("watch", help="이벤트 실시간 보기")
    p.add_argument("task_id")
    p.add_argument("--after-seq", type=int, default=0)
    p = sub.add_parser("web", help="브라우저로 열 일회용 링크 만들기")
    p.add_argument("task_id", nargs="?", default="")
    sub.add_parser("approve", help="승인").add_argument("request_id")
    p = sub.add_parser("deny", help="거부")
    p.add_argument("request_id")
    p.add_argument("--reason", default="")
    p = sub.add_parser("rework", help="최종 승인 대신 고쳐서 다시 올리게 하기")
    p.add_argument("request_id")
    p.add_argument("--reason", required=True, help="무엇을 고쳐야 하는지. 워커에게 그대로 전달")
    sub.add_parser("evidence", help="확정한 결과물의 검증 상태").add_argument("task_id")
    p = sub.add_parser("verify", help="확정한 뒤 달라진 결과물을 새로 검증")
    p.add_argument("task_id")
    p.add_argument("--worker", choices=WORKERS)
    p.add_argument("--live", action="store_true")
    p = sub.add_parser("settle", help="비용을 받지 못한 호출의 금액 적기")
    p.add_argument("call_id")
    p.add_argument("--usd", type=float, required=True)
    rem = sub.add_parser("remote", help="확정한 결과물의 원격 빌드(Windows)").add_subparsers(dest="sub", required=True)
    rem.add_parser("list", help="이 작업의 원격 요청과 상태").add_argument("task_id")
    p = rem.add_parser("plan", help="보낼 내용을 만들어 보기(외부 호출 없음)")
    p.add_argument("task_id")
    p.add_argument("--profile", required=True)
    for name, help_ in [("approve", "계획을 승인하고 한 번 보내기"), ("cancel", "계획 취소 또는 원격 취소 요청"),
                        ("check", "미확인 요청을 다시 찾기(다시 보내지 않음)"), ("abandon", "직접 확인한 미확인 요청을 닫기")]:
        rem.add_parser(name, help=help_).add_argument("run_id")
    pol = sub.add_parser("policy", help="정책 확인·적용·복귀").add_subparsers(dest="sub", required=True)
    pol.add_parser("check", help="policy.toml의 오류와 적용 전 변경 비교")
    pol.add_parser("show", help="적용된 정책").add_argument("--target", help="이 프로젝트의 유효 규칙과 예외")
    pol.add_parser("apply", help="policy.toml을 검증해 적용")
    pol.add_parser("history", help="적용 이력")
    pol.add_parser("rollback", help="이전에 적용했던 정책으로 되돌리기").add_argument("n", type=int)
    p = pol.add_parser("explain", help="실행 전 예상 판정")
    p.add_argument("--target", required=True)
    p.add_argument("--path", required=True)
    p.add_argument("--content-file", help="쓸 내용이 든 파일. 있으면 디자인 규칙까지 확인")
    a = ap.parse_args(argv)

    cfg = Config()
    if a.cmd in ("login", "logout"):
        return login(a, cfg)
    headers = {"Authorization": f"Bearer {cfg.token}"}  # 토큰은 헤더로만 전달
    base = f"127.0.0.1:{cfg.port}"

    try:
        if not verify_server(base, cfg.token):
            print(f"{base}에서 응답한 프로그램이 이 엔진의 서버가 아닙니다. 토큰을 보내지 않고 중단합니다.", file=sys.stderr)
            return 1
    except httpx.ConnectError:
        print(f"서버에 연결할 수 없습니다({base}). 먼저 서버를 시작하세요: .venv/bin/python -m hacknyang.api", file=sys.stderr)
        return 1

    if a.cmd == "watch":
        seq = a.after_seq
        try:
            with connect(f"ws://{base}/tasks/{a.task_id}/events?after_seq={seq}", additional_headers=headers) as ws:
                for raw in ws:
                    e = json.loads(raw)
                    seq = e["seq"]
                    show_event(e)
        except ConnectionClosed:
            pass
        except KeyboardInterrupt:
            pass
        except Exception as e:
            print(f"연결 실패: {e}", file=sys.stderr)
            return 1
        print(f"(스트림 종료. 이어 보기: hnctl watch {a.task_id} --after-seq {seq})")
        return 0

    try:
        with httpx.Client(base_url=f"http://{base}", headers=headers, timeout=30) as c:
            if a.cmd == "start":
                r = c.post("/tasks", json={"target": a.target, "task": a.task, "live": a.live, "worker": a.worker, "split": not a.one_line})
            elif a.cmd == "workers":
                r = c.get("/workers")
            elif a.cmd == "board":
                r = c.get("/board")
                if n := c.get("/notice").json():
                    show_notice(n)
                    c.post("/notice/seen")
            elif a.cmd == "status":
                r = c.get(f"/tasks/{a.task_id}")
            elif a.cmd == "approvals":
                r = c.get(f"/tasks/{a.task_id}/approvals", params={"all": a.all})
            elif a.cmd == "resume":
                r = c.post(f"/tasks/{a.task_id}/resume", json={"live": a.live, "worker": a.worker, "partial": a.partial})
            elif a.cmd in ("pause", "cancel", "clean"):
                r = c.post(f"/tasks/{a.task_id}/{a.cmd}")
            elif a.cmd == "approve":
                r = c.post(f"/approvals/{a.request_id}/approve")
            elif a.cmd == "evidence":
                r = c.get(f"/tasks/{a.task_id}/evidence")
            elif a.cmd == "verify":
                r = c.post(f"/tasks/{a.task_id}/verify", json={"live": a.live, "worker": a.worker})
            elif a.cmd == "settle":
                r = c.post(f"/calls/{a.call_id}/settle", json={"usd": a.usd})
            elif a.cmd == "rework":
                r = c.post(f"/approvals/{a.request_id}/rework", json={"reason": a.reason})
            elif a.cmd == "policy":
                r = policy_command(a, c)
            elif a.cmd == "remote":
                r = c.get(f"/tasks/{a.task_id}/remote") if a.sub == "list" else \
                    c.post(f"/tasks/{a.task_id}/remote", json={"profile": a.profile}) if a.sub == "plan" else c.post(f"/remote/{a.run_id}/{a.sub}")
            elif a.cmd == "web":
                r = c.post("/web/links")
            else:
                r = c.post(f"/approvals/{a.request_id}/deny", json={"reason": a.reason})
    except httpx.TransportError as e:
        print(f"서버와 통신하지 못했습니다: {e}", file=sys.stderr)
        return 1
    body = r.json()
    if r.status_code >= 400:
        d = body.get("detail", body)
        d = d if isinstance(d, dict) else {"code": "error", "message": str(d)}
        print(f"오류({r.status_code} {d.get('code')}): {d.get('message')}", file=sys.stderr)
        return 1
    if a.cmd == "policy":
        return show_policy_result(a, body)
    if a.cmd == "web":
        print(f"{CODE_TTL}초 안에 브라우저에서 여세요(한 번만 쓸 수 있습니다):")
        print(f"{body['url']}#code={body['code']}" + (f"&t={a.task_id}" if a.task_id else ""))
    elif a.cmd == "workers":
        show_workers(body)
    elif a.cmd == "board":
        show_board(body)
    elif a.cmd == "evidence":
        show_evidence(body)
    elif a.cmd == "remote":
        for r in body["runs"] if a.sub == "list" else [body]:
            show_remote(r)
        if a.sub == "list" and not body["runs"]:
            print("원격 요청이 없습니다" + (f". 쓸 수 있는 프로필: {', '.join(body['profiles'])}" if body["available"] else ""))
    elif a.cmd == "approvals":
        if not body:
            print("대기 중인 승인 요청이 없습니다")
        for item in body:
            show_approval(item)
    elif a.cmd in ("approve", "deny", "rework"):
        print(f"{ {'approve': '승인', 'deny': '거부', 'rework': '재작업 요청'}[a.cmd]} 처리됨: {body['request_id']}"
              + (" (중복 요청 — 이미 같은 결정이 기록되어 있음)" if body["duplicate"] else ""))
    else:
        show_task(body)
    return 0


if __name__ == "__main__":
    sys.exit(main())
