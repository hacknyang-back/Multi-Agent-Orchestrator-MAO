// 원장의 기록을 사무실의 말로 옮긴다: 어느 냥이가, 무엇을, 어떤 모습으로. 그림과 DOM은 모른다.
// 기록 하나(event)가 장면 하나(beat)가 된다. beat = { task, ts, text: 기록 목록의 한 문장, acts: 그림에 시킬 것, hold: 다음 장면까지 둘 시간(초) }
// trip은 걷는 냥이가 네오에게 다녀오는 시간(초). 움직임을 보여 줄 때만 hold에 더한다.
// 기록에 없는 일은 만들지 않는다.
import { errand } from "/office-walk.js";

/** 냥이 표. part는 그림에서의 자리(office-parts.js), walks는 걷는 그림이 있는 냥이(office-walk-parts.js). 배정을 바꾸려면 이 표와 아래 HOME, BUILDERS만 고친다. */
export const CATS = {
  archon: { part: "archon", name: "아르콘", code: "MAO", job: "지휘와 판정", core: true, idle: "지휘하는 중" },
  neo: { part: "neo", name: "네오", code: "HKC", job: "설계", core: true, idle: "책 읽는 중" },
  prompt: { part: "prompt", walks: true, name: "프롬프트", code: "LAC", job: "구현", idle: "일을 기다리는 중" },
  dock: { part: "dock", walks: true, name: "독", code: "DAC", job: "구현", idle: "컨테이너 정리하는 중" },
  cube: { part: "cube", walks: true, name: "큐브", code: "KAC", job: "구현", idle: "일을 기다리는 중" },
  rescue: { part: "scarf", name: "레스큐", code: "FRC", job: "한도에 걸린 일 이어받기", idle: "일을 기다리는 중" },
  scout: { part: "scout", walks: true, name: "스카우트", code: "KSC", job: "시험", idle: "일을 기다리는 중" },
  aegis: { part: "aegis", walks: true, name: "이지스", code: "FAC", job: "정책 검사", idle: "높은 곳에서 지켜보는 중" },
  loupe: { part: "loupe", walks: true, name: "루페", code: "DFC", job: "코드 리뷰", idle: "일을 기다리는 중" },
  sentinel: { part: "sentinel", name: "센티넬", code: "SOC", job: "요구사항 검증", idle: "레이더 들여다보는 중" },
  vault: { part: "gold", name: "볼트", code: "PVC", job: "커밋과 태그 보관", idle: "보관함 살펴보는 중" },
  snap: { part: "camera", name: "스냅", code: "SCC", job: "검증 증거 남기기", idle: "사진 찍을 거리 찾는 중" },
  atlas: { part: "atlas", name: "아틀라스", code: "ITOC", job: "새 요청 받기", idle: "전화 받는 중" },
  access: { part: "access", name: "액세스", code: "TAC", job: "원격 빌드", idle: "일을 기다리는 중" },
  maestro: { part: "maestro", name: "마에스트로", code: "DBOC", job: "대기조", idle: "러그에서 쉬는 중" },
  trace: { part: "trace", name: "트레이스", code: "MFC", job: "대기조", idle: "의자에서 쉬는 중" },
  prism: { part: "prism", name: "프리즘", code: "SAC", job: "대기조", idle: "모니터 보는 중" },
  flow: { part: "flow", name: "플로우", code: "WFC", job: "대기조", idle: "흐름도 그리는 중" },
  noah: { part: "noah", name: "노아", code: "DRC", job: "제품 준비 중", idle: "서버 옆에서 쉬는 중" },
};
/** 걷는 냥이가 지금 갈 곳. st는 가장 급한 일의 상태, fresh는 새로 맡은 일의 구슬을 아직 받지 않았는가, free는 쉬는 사무실에서 책을 보러 나섰는가. 일이 언제나 먼저다 */
export const goal = (st, fresh, free) => st === "wait" ? "moon" : fresh ? "neo" : free && st === "rest" ? "shelf" : "home";
const HOME = { design: "neo", test: "scout", policy: "aegis", code_review: "loupe", req_review: "sentinel", judge: "archon", plan: "archon", split: "archon", work: "archon", final: "archon", commit: "vault", remote: "access" };
/** 구현은 작업마다 돌아가며 맡는다. 만든 차례(order)로 고르므로 다시 열어도, 다시 재생해도 같은 냥이다. */
const BUILDERS = ["prompt", "dock", "cube"];
export const STAGES = [["design", "설계"], ["implement", "구현"], ["test", "시험"], ["policy", "정책 검사"], ["code_review", "코드 리뷰"], ["req_review", "요구사항 검증"], ["judge", "통합 판정"], ["final", "최종 승인"], ["commit", "커밋과 태그"]];
const AT = Object.fromEntries(STAGES.map(([k], i) => [k, i]));
const LABEL = { design: "설계", implement: "구현", test: "시험", policy: "정책 검사", code_review: "리뷰", req_review: "검증", judge: "판정", plan: "수정 계획", commit: "보관", remote: "원격 빌드", split: "승인 요청", work: "지휘" };
/** 진행판의 네 칸: 설계, 구현, 검증, 확정 */
const COLUMN = { design: 0, split: 0, implement: 1, work: 1, plan: 1, test: 2, policy: 2, code_review: 2, req_review: 2, judge: 3, final: 3, commit: 3, remote: 3 };
const TOOL = { Read: "읽는 중", Glob: "파일을 찾는 중", Grep: "내용을 찾는 중", Write: "쓰는 중", Edit: "고치는 중" };
const REMOTE = {
  checking: "보내기 전에 확인합니다", sending: "보냅니다", running: "원격에서 돌립니다", cancel_requested: "취소해 달라고 했습니다", collecting: "결과를 확인합니다",
  unknown: "생겼는지 알 수 없어 확인이 필요합니다", passed: "통과했습니다", failed: "실패했습니다", rejected: "결과를 받지 않았습니다", refused: "보내지 않았습니다", cancelled: "취소했습니다", abandoned: "직접 확인하고 닫았습니다",
};
const has = (word) => { const c = word.charCodeAt(word.length - 1) - 0xac00; return c >= 0 && c < 11172 && c % 28 > 0; };  // 받침이 있는가
export const ga = (word) => word + (has(word) ? "이" : "가");
const ms = (iso) => iso ? Date.parse(iso) : null;

/** say = { worker(key): 워커 이름, why(code): 멈춘 까닭, clock(iso): 시각 }. 화면의 다른 곳과 같은 말을 쓴다. */
export function createStory(say) {
  const tasks = new Map();
  const cat = (id) => CATS[id].name;

  /** 처음 보는 작업이면 만들고, 아는 작업이면 이름과 상태만 새로 적는다. */
  function meet(info) {
    let t = tasks.get(info.id);
    if (!t) tasks.set(info.id, t = { seq: 0, jobs: new Map(), naps: new Map(), asks: new Map(), steps: {}, last: null, round: 0 });
    return Object.assign(t, info, { builder: BUILDERS[(info.order ?? 0) % BUILDERS.length], tone: (info.order ?? 0) % 4 });
  }

  // ── 냥이에게 일을 붙이고 떼는 일. 냥이 하나가 여러 작업의 일을 함께 가질 수 있어 작업과 단계로 구분한다 ──
  const key = (t, step) => `${t.id}:${step}`;
  function put(t, step, who, st, more = {}) {
    const old = t.jobs.get(step), job = { cat: who, st, label: LABEL[step], ...more };
    t.jobs.set(step, job);
    return [old && old.cat !== who ? ["job", old.cat, key(t, step), null] : null, ["job", who, key(t, step), { ...job, title: t.title, item: t.item, worker: more.worker ?? old?.worker }]];
  }
  function take(t, step, hop = false) {
    const old = t.jobs.get(step);
    t.jobs.delete(step);
    return old ? [["job", old.cat, key(t, step), null, hop]] : [];
  }
  const wake = (t, who, hop = false) => t.naps.delete(who) ? [["job", who, `${t.id}:nap`, null, hop]] : [];
  function nap(t, who, worker, until) {
    t.naps.set(who, { worker, until: ms(until) });
    return ["job", who, `${t.id}:nap`, { st: "limit", label: "한도", title: t.title, worker, until }];
  }
  /** 풀린다고 한 시각이 지난 냥이를 깨운다. 멈춘 작업의 냥이는 엔진이 다시 시작할 때 깬다(until이 없다). */
  const rested = (t, now) => [...t.naps].filter(([, n]) => n.until && n.until + 5000 < now).flatMap(([c]) => wake(t, c, true));
  const answer = (t, id, ok) => t.asks.delete(id) ? [["answer", id, ok]] : [];
  const note = (t, step, mark = "") => { t.last = step; return ["note", t.id, { col: COLUMN[step] ?? 0, mark, tone: t.tone }]; };
  const clear = (t) => [...[...t.jobs.keys()].flatMap((s) => take(t, s)), ...[...t.naps.keys()].flatMap((c) => wake(t, c)), ...[...t.asks.keys()].flatMap((id) => answer(t, id, false))];
  /** 단계 표. 앞 단계를 다시 시작하면 그 뒤의 결과는 더는 지금 상태가 아니다. */
  function mark(t, step, st, who) {
    if (st === "on") for (const s of Object.keys(t.steps)) if (AT[s] > AT[step] && !(step === "code_review" && s === "req_review")) delete t.steps[s];
    t.steps[step] = { st, who: who ?? t.steps[step]?.who };
  }
  /** 끝나지 않은 단계를 '멈춤'으로. */
  function halt(t) { for (const s of Object.values(t.steps)) if (["on", "wait"].includes(s.st)) s.st = "off"; }
  /** 이 단계를 맡을 냥이. 제 담당이 한도에 걸려 쉬는데 다른 워커가 부르면 레스큐가 이어받는다. */
  function whose(t, step, worker) {
    const home = step === "implement" ? t.builder : HOME[step];
    return worker && t.naps.has(home) && t.naps.get(home).worker !== worker ? "rescue" : home;
  }

  const TOLD = {
    design: (c) => `${ga(c)} 설계를 시작했습니다`, implement: (c, n) => n ? `${ga(c)} 고쳐서 다시 만듭니다(${n}번째)` : `${ga(c)} 구현을 맡았습니다`, test: (c) => `${ga(c)} 시험을 돌립니다`,
    policy: (c) => `${ga(c)} 정책을 지켰는지 봅니다`, code_review: (c) => `${ga(c)} 코드를 리뷰합니다`, req_review: (c) => `${ga(c)} 요구사항을 따로 검증합니다`, judge: (c) => `${ga(c)} 결과를 모아 판정합니다`, plan: () => null,
  };
  const stuck = (t) => put(t, "implement", whose(t, "implement", t.worker), "stuck", { label: "막혔어요", doing: "고칠 곳을 기다리는 중" });

  function state(t, d) {
    const over = ["succeeded", "failed", "cancelled"].includes(d.to);
    if (d.from === null && t.goal_id) return { text: null, hold: 0, acts: [note(t, "implement")] };  // 맡긴 말은 목표의 기록(part_started)이 한다
    if (over && t.goal_id && d.to === "succeeded") return { text: `나눠 맡은 일 '${t.title}'이 끝났습니다`, hold: 1, acts: [...clear(t), ["note", t.id, { col: 2, mark: "done", tone: t.tone }]] };
    if (d.from === null) return { text: `아틀라스가 새 요청을 받았습니다: ${t.title}`, hold: 1.8, acts: [["flash", "atlas", "새 요청", 6], ["paper", "atlas", null], note(t, "design")] };
    if (over) {
      const acts = clear(t), step = t.last ?? "design";
      if (d.to === "succeeded" && d.reason === "goal_partial") return { text: "끝난 일만 확정했습니다. 남은 일이 있습니다", hold: 2, acts: [...acts, ["note", t.id, { col: 3, mark: "off", tone: t.tone }]] };
      if (d.to === "succeeded") return { text: "작업이 모두 끝났습니다", hold: 3, acts: [...acts, ["note", t.id, { col: 3, mark: "done", tone: t.tone }], ["party"]] };
      halt(t);
      return { text: d.to === "failed" ? `작업이 실패로 끝났습니다. ${say.why(d.reason)}` : "작업을 취소했습니다", hold: 1.5, acts: [...acts, ["note", t.id, { col: COLUMN[step] ?? 0, mark: "off", tone: t.tone }]] };
    }
    if (d.to === "stopped") {
      halt(t);
      const limit = Boolean(d.resume_at) || d.reason === "usage_limit", rest = ["user_pause", "server_restart"].includes(d.reason), step = t.jobs.size ? [...t.jobs.keys()].at(-1) : t.last ?? "judge";
      const doing = [...t.jobs.entries()].filter(([, j]) => j.st !== "limit"), acts = [];
      if (limit) {
        for (const [s, j] of doing) acts.push(...take(t, s), nap(t, j.cat, t.worker, d.resume_at));
        if (!doing.length && !t.naps.size) acts.push(nap(t, whose(t, step), t.worker, d.resume_at));
        for (const n of t.naps.values()) n.until = null;  // 시각이 지나도 엔진이 다시 시작할 때까지 쉰다
        return { text: d.resume_at ? `한도가 풀리면 이어갑니다. ${say.clock(d.resume_at)}` : "한도에 걸려 멈췄습니다", hold: 1.5, acts: [...acts, note(t, step, "wait")] };
      }
      for (const [s, j] of doing.length ? doing : [[step === "final" ? "judge" : step, { cat: whose(t, step) }]])
        acts.push(...put(t, s, j.cat, rest ? "pause" : "stuck", { label: "멈춤", doing: rest ? "작업이 멈춰 쉬는 중" : "작업이 멈춰 도움을 기다리는 중" }));
      return { text: `작업이 멈췄습니다. ${say.why(d.reason)}`, hold: 1.5, acts: [...acts, note(t, step, rest ? "wait" : "stuck")] };
    }
    if (d.from === "stopped") {  // 다시 시작: 멈춰 있던 냥이를 깨운다. 한도에 걸린 냥이는 한도가 풀렸거나 워커가 같을 때 깬다
      const acts = [...t.jobs.keys()].flatMap((s) => take(t, s));
      if (d.reason === "auto_resume") acts.push(...[...t.naps.keys()].flatMap((c) => wake(t, c, true)));
      return { text: d.reason === "auto_resume" ? "한도가 풀려 하던 곳부터 이어갑니다" : "멈췄던 작업을 다시 시작합니다", hold: 1, acts: [...acts, note(t, t.last ?? "design")] };
    }
    return d.reason === "policy_changed" ? { text: "정책이 바뀌어 새 정책으로 다시 확인합니다", hold: 1, acts: [] } : null;
  }

  const FOLD = {
    state: (t, d) => state(t, d),
    step_started(t, d, step) {
      if (!HOME[step] && step !== "implement") return null;
      if (d.worker) t.worker = d.worker;
      const who = whose(t, step, d.worker), acts = [...wake(t, who), ...(step === "implement" ? take(t, "plan") : []), ...put(t, step, who, "work", { worker: d.worker }), note(t, step)];
      if (AT[step] !== undefined) mark(t, step, "on", who);
      if (who !== "archon") acts.push(["stream", who, key(t, step), t.tone]);
      return { text: TOLD[step](cat(who), d.round), hold: step === "plan" ? .8 : 1.6, trip: CATS[who].walks ? errand(who).secs : 0, acts };
    },
    step_done(t, d, step) { mark(t, step, "done"); return { text: { design: "설계가 끝났습니다", implement: "구현이 끝났습니다" }[step] ?? null, hold: .7, acts: take(t, step, true) }; },
    step_reused(t, d, step) { mark(t, step, "done", whose(t, step)); return { text: `앞선 ${LABEL[step]} 결과를 그대로 씁니다`, hold: .6, acts: [note(t, step)] }; },
    test_result: (t, d) => checked(t, "test", d.passed, "시험을 모두 통과했습니다", "시험이 실패했습니다"),
    policy_result: (t, d) => checked(t, "policy", d.passed, "정책 검사를 통과했습니다", `정책을 어긴 곳이 ${d.violation_count ?? 0}건 있습니다`),
    review_result(t, d, step) {
      const who = cat(t.jobs.get(step)?.cat ?? HOME[step]);
      mark(t, step, { pass: "done", changes: "bad" }[d.verdict] ?? "dim");
      return { text: { pass: `${who}의 검토를 통과했습니다`, changes: `${ga(who)} 고칠 곳을 찾았습니다` }[d.verdict] ?? `${ga(who)} 결론을 내지 못했습니다`, hold: .9, acts: take(t, step, true) };
    },
    judge_result(t, d) {
      const good = d.route === "approve", acts = take(t, "judge", good);
      mark(t, "judge", { approve: "done", ask: "wait", review: "dim" }[d.route] ?? "bad");
      if (["rework", "hold", "fail"].includes(d.route)) acts.push(...stuck(t), note(t, "implement", "stuck"));
      return { text: `아르콘의 판정: ${{ approve: "확정을 물어봐도 됩니다", ask: "사람이 정해야 합니다", rework: "고쳐야 합니다", review: "검토를 다시 맡깁니다" }[d.route] ?? "더 진행하지 않습니다"}`, hold: 1.2, acts };
    },
    plan: (t) => ({ text: "아르콘이 고칠 곳을 정리했습니다", hold: .8, acts: take(t, "plan", true) }),
    tool_request(t, d, step) {
      const job = t.jobs.get(step);
      return job?.st === "work" ? { text: null, hold: 0, acts: put(t, step, job.cat, "work", { worker: job.worker, doing: `${d.path ?? "허용되지 않는 경로"} ${TOOL[d.tool] ?? d.tool}` }) } : null;
    },
    approval_needed(t, d, step) {
      const old = t.jobs.get(step), who = old?.cat ?? whose(t, step, t.worker);
      t.asks.set(d.request_id, { step, path: d.path });
      return { text: `${ga(cat(who))} ${d.path} 파일을 써도 되는지 묻습니다`, hold: 1.4, acts: [...put(t, step, who, "wait", { worker: old?.worker, label: "승인 요청", doing: `${d.path} 쓰기 승인을 기다리는 중` }), ["ask", d.request_id, who], note(t, step, "wait")] };
    },
    plan_ready(t, d) {
      t.asks.set(d.request_id, { step: "split" });
      return { text: "아르콘이 일을 나눈 계획을 보여 줍니다", hold: 1.6, acts: [...put(t, "split", "archon", "wait", { label: "승인 요청", doing: "나눈 계획의 승인을 기다리는 중" }), ["ask", d.request_id, "archon"], note(t, "split", "wait")] };
    },
    plan_rejected: (t, d) => ({ text: d.again ? "나눈 계획을 쓸 수 없어 다시 세웁니다" : "나눈 계획을 쓸 수 없습니다", hold: 1.2, acts: [note(t, "design", "stuck")] }),
    part_started(t, d) {
      const first = t.jobs.has("work") ? [] : put(t, "work", "archon", "work", { doing: "나눠 맡긴 일을 지휘하는 중" });
      if (t.steps.implement?.st !== "on") mark(t, "implement", "on", "archon");
      return { text: `아르콘이 '${tasks.get(d.task)?.title ?? d.item}' 일을 ${d.again ? "다시 " : ""}맡겼습니다`, hold: .8, acts: [...first, note(t, "work")] };
    },
    merged(t, d) { mark(t, "implement", "done"); return { text: `아르콘이 나눠 맡긴 일 ${d.items.length}개를 합쳤습니다`, hold: 1.2, acts: take(t, "work", true) }; },
    merge_conflict: (t) => ({ text: "두 일이 같은 곳을 다르게 바꿔, 하나를 다시 맡깁니다", hold: 1.6, acts: [note(t, "work", "stuck")] }),
    final_approval_requested(t, d) {
      t.asks.set(d.request_id, { step: "final" }); mark(t, "final", "wait", "me");
      return { text: "아르콘이 최종 승인을 기다립니다", hold: 1.6, acts: [...put(t, "final", "archon", "wait", { label: "승인 요청", doing: "최종 승인을 기다리는 중" }), ["ask", d.request_id, "archon"], note(t, "final", "wait")] };
    },
    approval_decided(t, d) {
      const a = t.asks.get(d.request_id), ok = d.decision === "approved", acts = answer(t, d.request_id, ok), what = d.subject ?? a?.path;
      if (d.kind === "tool") {
        const step = a?.step ?? "implement", job = t.jobs.get(step);
        if (job) acts.push(...put(t, step, job.cat, "work", { worker: job.worker, doing: ok ? `${what} 쓰는 중` : "거절한 까닭을 읽는 중" }), note(t, step));
        return { text: `${what} 쓰기를 ${ok ? "승인" : "거절"}했습니다`, hold: 1.8, acts };
      }
      if (a?.step === "split") return { text: { approved: "나눈 계획을 승인했습니다", rework: "계획을 다시 세워 달라고 했습니다" }[d.decision] ?? "나눈 계획을 거절했습니다", hold: 1.4, acts: [...acts, ...take(t, "split", ok), note(t, ok ? "work" : "design")] };
      mark(t, "final", ok ? "done" : "bad", "me");
      return { text: { approved: "결과를 최종 승인했습니다", rework: "고쳐서 다시 올려 달라고 했습니다" }[d.decision] ?? "결과를 거절했습니다", hold: 1.8, acts: [...acts, ...take(t, "final", ok), ...(d.decision === "rework" ? [...stuck(t), note(t, "implement", "stuck")] : [note(t, "final")])] };
    },
    approval_void(t, d) { return gone(t, d.request_id, "승인 요청이 무효가 되었습니다"); },
    approval_expired(t, d) { return gone(t, d.request_id, "답이 없어 승인 요청이 만료되었습니다"); },
    usage_limit(t, d, step) {
      const who = t.jobs.get(step)?.cat ?? whose(t, step ?? "implement", d.worker);
      return { text: `${ga(cat(who))} ${say.worker(d.worker)} 한도에 걸렸습니다`, hold: 2, acts: [...take(t, step), nap(t, who, d.worker, d.until), note(t, step ?? t.last ?? "implement", "wait")] };
    },
    usage_limit_cleared(t, d) {
      const up = [...tasks.values()].flatMap((x) => [...x.naps].filter(([, n]) => n.worker === d.worker).flatMap(([c]) => wake(x, c, true)));
      return { text: d.why === "user" ? `${say.worker(d.worker)}에 지금 다시 시켜 봅니다` : `${say.worker(d.worker)} 한도가 풀렸습니다`, hold: 1, acts: up };
    },
    worker_switched(t, d, step) {
      t.worker = d.to;
      const from = [...t.naps.keys()].at(-1), at = step ?? t.last ?? "implement", to = whose(t, at, d.to);
      return { text: `${ga(cat(to))} ${say.worker(d.to)}로 이어받습니다`, hold: 1.9, acts: from && from !== to ? [["paper", from, to]] : [] };
    },
    side_effect(t, d) {
      if (d.status === "withdrawn") return { text: "확정하려던 기록을 거두었습니다", hold: 1, acts: take(t, "commit") };
      if (d.key === "commit" && d.status === "intended") { mark(t, "commit", "on", "vault"); return { text: "볼트가 커밋과 태그를 만듭니다", hold: 2.2, acts: [...put(t, "commit", "vault", "work"), ["stream", "vault"], note(t, "commit")] }; }
      if (d.key === "tag" && d.status === "done") { mark(t, "commit", "done"); return { text: "커밋과 태그를 저장소에 남겼습니다", hold: 1, acts: take(t, "commit", true) }; }
      return null;
    },
    evidence_written: () => ({ text: "스냅이 검증 증거를 남겼습니다", hold: .8, acts: [["flash", "snap", "찰칵", 4]] }),
    remote_planned(t, d) {
      t.asks.set(d.request_id, { step: "remote" });
      return { text: "액세스가 원격 빌드를 보내도 되는지 묻습니다", hold: 1.4, acts: [...put(t, "remote", "access", "wait", { label: "승인 요청", doing: "원격 빌드 승인을 기다리는 중" }), ["ask", d.request_id, "access"]] };
    },
    remote_state(t, d) {
      const busy = ["checking", "sending", "running", "cancel_requested", "collecting"].includes(d.to), acts = answer(t, d.request_id, d.to === "checking");
      if (busy) acts.push(...put(t, "remote", "access", "work", { doing: `원격 빌드 ${{ collecting: "결과를 확인하는 중", cancel_requested: "취소를 기다리는 중" }[d.to] ?? "맡긴 중"}` }));
      else if (d.to === "unknown") acts.push(...put(t, "remote", "access", "stuck", { label: "확인 필요", doing: "원격 빌드가 생겼는지 모르는 중" }));
      else acts.push(...take(t, "remote", d.to === "passed"));
      return { text: `원격 빌드: ${REMOTE[d.to] ?? d.to}`, hold: 1, acts };
    },
  };
  function checked(t, step, ok, good, bad) {
    mark(t, step, ok ? "done" : "bad");
    return { text: ok ? good : bad, hold: ok ? .9 : 2.4, acts: [...take(t, step, ok), ...(ok ? [] : [...stuck(t), note(t, "implement", "stuck")])] };
  }
  function gone(t, id, text) {
    const a = t.asks.get(id);
    if (!a) return null;
    if (a.step === "final") delete t.steps.final;
    return { text, hold: 1, acts: [...answer(t, id, false), ...(t.jobs.get(a.step)?.st === "wait" ? take(t, a.step) : [])] };  // 이미 '멈춤'으로 바뀐 냥이는 그대로 둔다
  }

  return {
    meet, get: (id) => tasks.get(id),
    /** 기록 하나를 장면으로. 이미 본 기록과 사무실에 뜻이 없는 기록은 null. */
    tell(e) {
      const t = tasks.get(e.task_id);
      if (!t || e.seq <= t.seq || !Object.hasOwn(FOLD, e.kind)) return null;
      t.seq = e.seq;
      const up = rested(t, ms(e.ts)), b = FOLD[e.kind](t, e.data, e.step) ?? (up.length ? { text: null, hold: 0, acts: [] } : null);
      return b && { task: t.id, ts: ms(e.ts), kind: e.kind, ...b, acts: [...up, ...b.acts.filter(Boolean)], steps: Object.fromEntries(Object.entries(t.steps).map(([k, v]) => [k, { ...v }])) };
    },
    rested: (now) => [...tasks.values()].flatMap((t) => rested(t, now)),
    /** 목록에서 빠진 작업을 사무실에서도 치운다. */
    forget(id) {
      const t = tasks.get(id);
      if (!t) return [];
      const acts = clear(t);
      tasks.delete(id);
      return [...acts, ["note", id, null]];
    },
  };
}
