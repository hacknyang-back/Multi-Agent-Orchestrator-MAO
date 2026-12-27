// 화면은 공개 API만 쓴다. 서버·에이전트에서 온 문자열은 전부 텍스트 노드로만 넣는다(innerHTML 없음).
const $ = (id) => document.getElementById(id);
const app = $("app");

// 글자 순서를 뒤집거나 숨기는 제어 문자는 눈에 보이게 바꾼다. 승인 화면의 코드가 실제와 다르게 보이지 않게(CLI와 같은 규칙).
const HIDDEN = /(?![\t\n])[\p{Cc}\p{Cf}\p{Zl}\p{Zp}\p{Default_Ignorable_Code_Point}]/gu;
const plain = (s) => s.replace(HIDDEN, (c) => `\\u${c.codePointAt(0).toString(16).padStart(4, "0")}`);

function el(tag, props = {}, ...kids) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
    else if (k in node) node[k] = v;
    else node.setAttribute(k, v);
  }
  node.append(...kids.flat(Infinity).filter((k) => k !== null && k !== undefined && k !== false)
    .map((k) => typeof k === "string" ? plain(k) : k));
  return node;
}

// ── 서버 통신 ──
class ApiError extends Error {
  constructor(status, code, message) { super(message); this.status = status; this.code = code; }
}

async function api(path, { method = "GET", body, headers = {} } = {}) {
  let r;
  try {
    r = await fetch(path, {
      method, headers: { ...headers, "X-HN-Web": "1", ...(body ? { "Content-Type": "application/json" } : {}) },
      body: body ? JSON.stringify(body) : undefined,
    });
  } catch { throw new ApiError(0, "offline", "서버에 연결할 수 없습니다. 서버가 켜져 있는지 확인하세요"); }
  const data = r.status === 204 ? null : await r.json().catch(() => null);
  if (r.ok) return data;
  const d = data?.detail;
  if (r.status === 401 && path !== "/web/session") showConnect();
  throw new ApiError(r.status, d?.code, d?.message ?? "요청을 처리하지 못했습니다. 입력을 확인하세요");
}

let toastTimer;
function toast(text) {
  $("toast").textContent = plain(text);
  $("toast").hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { $("toast").hidden = true; }, 6000);
}

/** 요청이 끝날 때까지 같은 묶음의 버튼을 모두 잠근다. 실제 중복 방지는 서버가 한다. */
async function once(group, work) {
  const buttons = [...group.querySelectorAll("button")].filter((b) => !b.disabled);
  buttons.forEach((b) => { b.disabled = true; });
  try { await work(); } catch (e) { toast(e.message); } finally { buttons.forEach((b) => { b.disabled = false; }); }
}

// ── 말 ──
const STATE = {
  queued: ["순서 대기", ""], running: ["실행 중", ""], waiting_approval: ["승인 대기", "wait"], stopped: ["멈춤", "wait"],
  succeeded: ["완료", "good"], cancelled: ["취소됨", ""], failed: ["실패", "bad"],
};
const REASON = {
  db_rollback: "이전 DB로 되돌리면서 끝냈습니다. 이어가려면 새 작업으로 시작하세요",
  user_pause: "직접 멈췄습니다. 재개하면 이어서 진행합니다", server_restart: "서버가 다시 시작되어 멈췄습니다. 재개하면 이어서 진행합니다",
  approval_timeout: "승인 시간이 지났습니다. 재개하면 다시 묻습니다", step_timeout: "단계가 제한 시간을 넘겼습니다",
  budget_exhausted: "예산에 도달해 새 호출을 막았습니다", cost_unknown: "비용을 확인하지 못한 호출이 있어 다음 유료 호출을 보류했습니다", cost_settled: "비용을 적었습니다. 재개하면 이어서 진행합니다",
  rework_limit: "재작업 한도 안에 시험을 통과하지 못했습니다", no_progress: "재작업했지만 결과가 그대로라 더 반복하지 않았습니다",
  rework_off: "시험이 실패했고, 정책이 자동 재작업을 끄고 있습니다", late_result: "멈춘 뒤 도착한 결과라 쓰지 않았습니다", git_mismatch: "확정 기록과 실제 저장소가 달라 멈췄습니다. 덮어쓰지 않습니다",
  approval_rework: "고쳐서 다시 올리는 중입니다", unapproved_change: "승인하지 않은 파일이 바뀌어 중단했습니다",
  final_rejected: "최종 승인을 거절했습니다", user_cancel: "직접 취소했습니다", session_missing: "에이전트 세션 기록을 찾을 수 없습니다",
  policy_changed: "실행 중에 정책이 바뀌어 멈췄습니다. 재개하면 새 정책으로 다시 확인합니다",
  policy_unavailable: "적용할 정책을 확인할 수 없어 변경을 보류했습니다",
  policy_denied: "지금 정책이 금지하는 변경이 들어 있습니다. 정책을 고친 뒤 재개하거나 취소하세요",
  policy_violation: "결과물이 정책을 어깁니다. 정책을 고친 뒤 재개하거나 취소하세요",
  usage_limit: "구독 한도에 닿았고 스스로 이어갈 수 없습니다. 재개하면 지금 다시 시도합니다", auto_resume: "구독 한도가 풀려 이어갑니다",
  paid_credit: "구독 한도를 넘어 유료 추가 사용량으로 처리된 응답을 받아 멈췄습니다. 계정 설정에서 추가 사용량을 끄고 재개하세요",
  login_required: "구독 로그인이 필요합니다. 터미널에서 로그인한 뒤 재개하세요", worker_not_ready: "이 워커를 쓸 준비가 되지 않았습니다",
  provider_refused: "공급자가 요청을 거절했습니다. 까닭을 확인한 뒤 재개하세요", model_unknown: "설정한 모델을 이 버전의 Codex가 모릅니다",
  worktree_missing: "작업 폴더를 찾을 수 없습니다", git_error: "Git 상태가 예상과 달라 멈췄습니다",
  runner_exit: "에이전트 프로세스가 답을 마치지 못하고 끝났습니다. 재개하면 이어서 진행합니다", sdk_error: "에이전트 연결 프로그램이 오류로 끝났습니다. 재개하면 이어서 진행합니다",
  session_mismatch: "에이전트가 요청과 다른 세션으로 시작해 멈췄습니다", context_full: "대화가 길어져 에이전트가 더 읽을 수 없습니다. 작업을 나누어 새로 시작하세요",
  test_timeout: "시험이 제한 시간 안에 끝나지 않았습니다", test_output_limit: "시험 출력이 너무 많아 중단했습니다", test_infra_error: "시험 도구를 실행하지 못했습니다. 코드가 아니라 시험 환경을 확인하세요",
  probe_name_taken: "재현 시험에 쓸 파일 이름이 저장소에 이미 있습니다", approval_void: "최종 승인 요청이 무효가 되었습니다", approval_mismatch: "승인한 결과물과 확정할 내용이 달라 멈췄습니다",
  approval_without_test: "이 결과물에 대한 통과한 시험이 없어 승인 요청을 만들지 않았습니다", approval_without_policy: "이 결과물에 대한 정책 검사가 없어 승인 요청을 만들지 않았습니다",
  plan_rejected: "나눈 계획을 쓸 수 없어 끝냈습니다. 요청을 더 작게 나누거나 '한 줄로만'으로 새로 시작하세요", goal_incomplete: "나눠 맡은 일이 다 끝나지 않았습니다. 재개하면 남은 일을 다시 합니다",
  record_failed: "멈춘 때의 기록을 저장하지 못했습니다. 디스크 여유를 확인하고 재개하세요", no_tests: "확인할 시험이 하나도 없어 확정하지 않습니다", goal_partial: "끝난 일만 모아 확정했습니다. 남은 일이 있습니다", goal_stopped: "목표 작업이 멈춰 함께 멈췄습니다", merge_conflict: "다른 일과 같은 곳을 다르게 바꿔 합칠 수 없었습니다", part_done: "맡은 일을 끝내 목표에 넘겼습니다",
  approval_without_judgement: "이 결과물에 대한 통합 판정이 없어 승인 요청을 만들지 않았습니다", approval_without_review: "이 결과물에 대한 검토가 없어 승인 요청을 만들지 않았습니다",
  internal_error: "엔진에서 예상하지 못한 오류가 났습니다. 아래 내용을 확인한 뒤 재개하세요", graph_state_invalid: "진행 기록을 읽을 수 없어 멈췄습니다",
};
// 공급자가 붙인 코드(api_error_529, error_max_turns, codex_…)는 다 적어 둘 수 없다. 코드를 함께 보여 준다
const because = (code, otherwise) => REASON[code] ?? (/^(api_error|error|codex|agent)_/.test(code ?? "") ? `에이전트가 오류로 끝났습니다(${code}). 재개하면 이어서 진행합니다` : otherwise);
const STEPS = [["design", "설계"], ["implement", "구현"], ["test", "시험"], ["policy", "정책 검사"], ["code_review", "코드 리뷰"],
  ["req_review", "요구사항 검증"], ["judge", "통합 판정"], ["final", "최종 승인"]];
const STEP = { ...Object.fromEntries(STEPS), plan: "수정 계획", final_approval: "최종 승인", plan_approval: "나눈 계획 승인", split: "나눈 계획", work: "나눠 하기", merge: "합치기" };
const stepName = (key) => STEP[(key ?? "").split("#")[0]] ?? "";
const AGENTS = ["design", "implement", "code_review", "req_review"];  // 나머지는 엔진이 규칙대로 하고, 마지막은 사람이 한다
const TOOL = { Read: "읽는 중", Glob: "파일을 찾는 중", Grep: "내용을 찾는 중", Write: "쓰는 중", Edit: "고치는 중" };
const clip = (s, n = 140) => { const one = String(s ?? "").trim().split("\n")[0]; return one.length > n ? `${one.slice(0, n)}…` : one; };
const VERDICT = { pass: "통과", changes: "변경 필요", unknown: "미확인" };
const WORKER = { mock: "모의", claude: "Claude 구독", codex: "ChatGPT 구독(Codex)", "claude-api": "Claude API(유료)" };
const BY = { claude: "Claude", codex: "Codex", "claude-api": "Claude API" };
const SOURCE = { mock: "모의 값", plan: "구독", stub: "시험용 API 값", sdk: "SDK 추정", interrupted: "중단되어 미확인", manual: "직접 확인한 금액", unmatched: "요청 수와 맞지 않아 미확인" };
const JUDGE = { allow: ["허용", "good"], deny: ["거부", "bad"], ask: ["승인 필요", "wait"], advise: ["안내", ""] };
const time = (iso) => new Date(iso).toLocaleString("ko-KR", { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" });
const clock = (iso) => new Date(iso).toLocaleString("ko-KR", { ...(new Date(iso).toDateString() === new Date().toDateString() ? {} : { month: "long", day: "numeric" }), hour: "numeric", minute: "2-digit" });
const usd = (v, unknown) => v === null ? (unknown ? "미확인" : "추가 비용 없음") : `${v.toFixed(4)} USD${unknown ? " + 미확인분" : ""}`;

function stateTag(t) {
  const [text, tone] = t.resume_at ? ["한도 대기", ""] : t.state === "succeeded" && t.reason === "goal_partial" ? ["일부 확정", "wait"] : STATE[t.state] ?? [t.state, ""];  // 스스로 이어갈 작업은 '내 차례'가 아니다
  return el("span", { className: `state ${tone}` }, text);
}

/** 지휘석: 지금 상황을 한 문장으로. 연결이 끊기면 마지막으로 본 내용임을 함께 밝힌다. */
/** 제목이 따로 없는 화면(첫 화면, 연결 화면)에서는 이 문장이 h1이다. */
function band(h, title, sub, ...more) {
  return el("section", { className: "band", "aria-label": "지금 상황" }, el("div", { className: "archon" }), el("div", { className: "say" },
    el(h, {}, title), sub ? el("p", {}, sub) : "", more, el("p", { className: "old" }, "연결이 끊겨 마지막으로 확인한 상태를 보여 줍니다.")));
}

/** 읽지 못한 것을 '없음'으로 보이지 않는다. */
function unread(what, e, again) {
  return el("section", { className: "sheet stack" }, el("h2", {}, what), el("p", { className: "warn" }, `읽지 못했습니다. ${e.message}`),
    el("div", {}, el("button", { type: "button", onclick: again }, "다시 읽기")));
}

// 누르는 중에 버튼을 바꿔치우면 브라우저가 그 클릭을 버린다. 손을 뗄 때까지 다시 그리기를 미룬다.
let pressed = null, lift = null, lifting = null;
const hold = () => { clearTimeout(lifting); pressed ??= new Promise((r) => { lift = r; }); };
const release = (wait) => { clearTimeout(lifting); lifting = setTimeout(() => { lift?.(); pressed = lift = null; }, wait); };
addEventListener("pointerdown", (e) => { if (e.button === 0) hold(); }, true);
addEventListener("keydown", (e) => { if (e.key === " " && e.target.closest?.("button, summary")) hold(); }, true);  // 빈칸 키는 뗄 때 눌린다
for (const name of ["pointerup", "pointercancel", "keyup", "blur"]) addEventListener(name, (e) => { if (pressed && (name !== "keyup" || e.key === " ")) release(300); });  // 터치의 click은 손을 뗀 뒤 늦게 온다
addEventListener("click", () => release(0));

/** 다시 그려도 키보드 위치를 잃지 않는다: 같은 곳으로 가는 링크나 같은 글의 버튼으로 돌려놓는다. */
function redraw(box, ...nodes) {
  const held = box.contains(document.activeElement) ? document.activeElement : null;
  box.replaceChildren(...nodes.flat(Infinity).filter(Boolean));
  if (held) (held.isConnected ? held : [...box.querySelectorAll("a, button, summary, pre")].find((x) => held.hash ? x.hash === held.hash : x.textContent === held.textContent))?.focus({ preventScroll: true });
}

// ── 화면: 연결 ──
let stream = null, turn = 0;  // turn: 응답을 기다리는 사이 다른 화면으로 갔으면 그 응답을 그리지 않는다
function leave() { turn++; stream?.close(); stream = null; setLink(""); document.title = "HackNyang MAO"; }
function setLink(text, lost = false) {
  $("link").textContent = text;
  $("link").classList.toggle("lost", lost);
  document.body.classList.toggle("lost", lost);
}

function showConnect(message) {
  leave();
  app.replaceChildren(band("h1", "터미널에서 연결하세요", "이 화면은 서버를 켠 사람만 열 수 있습니다."), el("section", { className: "sheet stack" },
    message && el("p", { className: "warn" }, message),
    el("p", {}, "서버가 켜진 컴퓨터에서 ", el("code", {}, ".venv/bin/hnctl web"), " 을 실행하고, 나온 링크를 이 브라우저에서 여세요. 링크는 60초 동안 한 번만 쓸 수 있습니다.")));
}

// ── 화면: 첫 화면(결정할 일, 진행 중, 프로젝트) ──
const ASK = {
  tool: (a) => [`${STEP[a.step]} 에이전트의 파일 쓰기 승인: ${a.subject}`, "승인 필요"], split: () => ["일을 나눈 계획을 승인할지 결정", "승인 필요"], final: () => ["검토가 끝난 결과를 확정할지 결정", "승인 필요"],
  stopped: (a) => [because(a.reason, "작업이 멈췄습니다. 재개하거나 취소하세요"), "멈춤"], cost: (a) => [`${STEP[a.step] ?? a.step} 호출의 비용 확인`, "비용 확인"],
  remote_planned: () => ["원격 빌드를 보낼지 결정", "승인 필요"], remote_unknown: () => ["원격에 실행이 생겼는지 확인", "확인 필요"],
};
/** 한 프로젝트의 지금: [가장 급한 것 하나, 나머지를 푼 한 줄]. 결정할 일은 첫 화면의 목록과 같은 기준으로 센다. */
function standing(open, states) {
  const n = (f) => open.filter((t) => !t.goal_id && f(t)).length, all = Object.values(states).reduce((a, c) => a + c, 0);
  const now = [["결정할 일", open.reduce((a, t) => a + t.asks.length, 0), "wait"], ["진행 중", n((t) => t.state === "running"), ""], ["순서 대기", n((t) => t.state === "queued"), ""], ["한도 대기", n((t) => t.resume_at), ""]]
    .filter(([, k]) => k).map(([what, k, look]) => [`${what} ${k}건`, look]);
  const past = [["확정", states.succeeded], ["실패", states.failed], ["취소", states.cancelled]].filter(([, k]) => k).map(([what, k]) => `${what} ${k}건`);
  return [el("span", { className: `state ${now[0]?.[1] ?? ""}` }, now[0]?.[0] ?? (all ? "쉬는 중" : "작업 없음")),
    [...now.slice(1).map(([text]) => text), ...past].join(", ")];
}

/** 화면이 보이는 동안만 5초마다 다시 읽는다. 떠나거나 가려지면 묻지 않는다.
    shortcut: 여러 사람이 함께 보게 되면 WebSocket으로 바꾼다 */
function follow(mine, load) {
  let told = "";
  const ok = () => { if (mine === turn) { setLink(""); told = ""; } };
  const bad = (e) => {
    if (mine !== turn || e.status === 401) return;
    setLink(e.code === "offline" ? "서버에 연결할 수 없음" : "새로 읽지 못함", true);
    if (e.code !== "offline" && e.message !== told) toast(told = e.message);  // 까닭은 달라졌을 때 한 번만 알린다
  };
  const tick = () => { if (!document.hidden) load().then(ok, bad); };
  const timer = setInterval(tick, 5000);
  document.addEventListener("visibilitychange", tick);
  stream = { close() { clearInterval(timer); document.removeEventListener("visibilitychange", tick); } };
}

const taskRow = (t, main, tag, note) => el("li", {}, el("a", { href: `#/t/${t.goal_id ?? t.id}` }, el("span", {}, main), tag, el("span", { className: "soft" }, note)));

/** 나눠 맡기기의 화면(goal.js). 쓸 일이 있을 때 한 번만 받는다. 받지 못하면 그 화면을 그리지 않는다: 계획이 빠진 승인 단추를 보이지 않는다. */
let goal = null;
const views = async () => goal ??= (await import("/goal.js").catch(() => { throw new ApiError(0, "offline", "나눠 맡기기 화면을 읽지 못했습니다. 서버가 켜져 있는지 확인하고 새로 고침하세요"); })).make({ el, api, once, clip, clock, because });
async function readTask(id) {
  const t = await api(`/tasks/${id}`);
  if (t.goal || t.pending_approvals.some((a) => a.step === "split")) await views();
  return t;
}

async function showTargets() {
  const mine = turn;
  let seen = "";
  async function load() {
    const [{ targets }, b, news] = await Promise.all([api("/targets"), api("/board"), api("/notice")]);
    if (news) await views();
    await pressed;
    const now = JSON.stringify([targets, b, news]);
    if (mine !== turn || now === seen) return;
    seen = now;
    const held = document.activeElement?.getAttribute("href");
    const todo = b.open.flatMap((t) => t.asks.map((a) => [t, a])), own = b.open.filter((t) => !t.goal_id), busy = own.filter((t) => ["queued", "running"].includes(t.state)), rest = own.filter((t) => t.resume_at);  // 나눠 맡은 일은 목표 하나로 센다
    const line = busy.filter((t) => t.state === "queued").length, going = busy.length - line;  // 순서를 기다리는 작업은 앞 작업의 결정에 막혀 있을 수 있다
    document.title = `${todo.length ? `(${todo.length}) ` : ""}HackNyang MAO`;
    app.replaceChildren(
      todo.length ? band("h1", `결정할 일이 ${todo.length}건 있습니다`, [going && `다른 작업 ${going}건은 진행 중입니다.`, line && `${line}건은 앞선 작업이 끝나기를 기다립니다.`, rest.length && `${rest.length}건은 구독 한도가 풀리기를 기다립니다.`].filter(Boolean).join(" ") || "아래에서 하나씩 열어 결정하세요.")
        : busy.length ? band("h1", going ? `작업 ${going}건이 진행 중입니다${line ? `. ${line}건은 순서를 기다립니다` : ""}` : `작업 ${line}건이 순서를 기다립니다`, "승인 요청, 멈춘 작업, 비용 확인, 원격 빌드 승인은 없습니다.")
        : rest.length ? band("h1", `작업 ${rest.length}건이 구독 한도가 풀리기를 기다립니다`, `${clock(rest.map((t) => t.resume_at).sort()[0])}부터 스스로 이어갑니다. 결정할 일은 없습니다.`)
          : band("h1", "진행 중인 작업이 없습니다", "승인 요청, 멈춘 작업, 비용 확인, 원격 빌드 승인도 없습니다. 프로젝트를 골라 작업을 시작하세요."),
      news && goal.noticeView(news, () => { seen = ""; return load(); }),
      todo.length ? el("section", { className: "sheet todo" }, el("h2", {}, "결정할 일"), el("ul", { className: "list board" }, todo.map(([t, a]) => {
        const [what, tag] = ASK[a.kind](a);
        return taskRow(t, el("strong", {}, what), el("span", { className: "state wait" }, tag), `${time(a.since)}부터 기다림, ${t.target}: ${t.item ? `나눠 맡은 일 ${t.item}. ` : ""}${t.prompt}`);
      }))) : "",
      busy.length ? el("section", { className: "sheet" }, el("h2", {}, "진행 중과 순서 대기"), el("ul", { className: "list board" }, busy.map((t) =>
        taskRow(t, t.prompt, stateTag(t), `${t.target}, ${stepName(t.step) || "시작 준비"}`)))) : "",
      rest.length ? el("section", { className: "sheet" }, el("h2", {}, "한도가 풀리면 이어갈 작업"), el("ul", { className: "list board" }, rest.map((t) =>
        taskRow(t, t.prompt, stateTag(t), `${t.target}, ${clock(t.resume_at)}에 자동 재개`)))) : "",
      el("section", { className: "sheet" }, el("h2", {}, "프로젝트"),
        targets.length ? el("ul", { className: "list" }, targets.map((t) => {
          const [tag, more] = standing(b.open.filter((o) => o.target === t.name), t.states);
          return el("li", {}, el("a", { href: `#/p/${encodeURIComponent(t.name)}` }, el("strong", {}, t.name), tag, more && el("span", { className: "soft" }, more),
            el("span", { className: t.problem ? "warn" : "soft" }, t.problem ?? `저장소 ${t.repo}, 보호된 경로 ${t.protected.join(" ") || "없음"}`)));
        })) : el("p", {}, "등록된 프로젝트가 없습니다. 서버의 targets.toml에 저장소를 추가하세요.")),
      b.recent.length ? el("section", { className: "sheet" }, el("h2", {}, "최근 끝난 작업"), el("ul", { className: "list board" }, b.recent.map((t) =>
        taskRow(t, t.prompt, stateTag(t), `${t.target}, ${time(t.updated_at)}`)))) : "");
    if (held) document.querySelector(`main a[href="${CSS.escape(held)}"]`)?.focus();
  }
  try { await load(); } finally { if (mine === turn) follow(mine, load); }  // 처음에 읽지 못해도 고쳐지면 스스로 돌아온다
}

// ── 화면: 작업 시작과 목록 ──
const COST = { none: "AI를 부르지 않고 흐름만 확인합니다", plan: "구독 한도 안에서 씁니다. 추가 비용이 없습니다", api: "쓴 만큼 청구됩니다. 시작할 때마다 확인합니다" };
/** 누구에게 맡길지 고르는 칸. 쓸 수 있는 구독 워커가 있으면 그것을, 없으면 모의 워커를 미리 고른다. */
function workerPick(workers) {
  const shown = workers.filter((w) => w.ready || w.billing === "plan").sort((a, b) => ["plan", "none", "api"].indexOf(a.billing) - ["plan", "none", "api"].indexOf(b.billing));
  const first = shown.find((w) => w.ready && w.billing === "plan" && !w.limit) ?? shown.find((w) => w.ready && w.billing === "plan") ?? shown.find((w) => w.key === "mock");
  return el("fieldset", {}, el("legend", {}, "누구에게 맡길까요?"), shown.map((w) => el("label", { className: "pick" },
    el("input", { type: "radio", name: "worker", value: w.key, disabled: !w.ready, checked: w === first }),
    el("span", {}, el("strong", {}, w.title), el("span", { className: "soft" }, !w.ready ? w.problem
      : w.limit ? `${w.limit.detail}. ${w.limit.until ? `${clock(w.limit.until)}에 풀립니다` : "풀리는 시각은 모릅니다"}` : COST[w.billing])))));
}

async function showTasks(target) {
  const mine = turn;
  const [{ targets }, workers] = await Promise.all([api("/targets"), api("/workers")]);
  if (mine !== turn) return;
  if (!targets.some((t) => t.name === target)) return showMissing("프로젝트를 찾을 수 없습니다");
  const list = el("section", { className: "sheet tasks" });
  let seen = "";
  /** 목록만 다시 그린다. 쓰던 요청은 건드리지 않는다. 달라진 것이 있을 때만 전체 목록을 받는다. */
  async function load() {
    const [{ targets: all }, b] = await Promise.all([api("/targets"), api("/board")]);
    const states = all.find((t) => t.name === target)?.states ?? {}, open = b.open.filter((t) => t.target === target), now = JSON.stringify([states, open]);
    if (now === seen) return;
    const tasks = await api(`/tasks?target=${encodeURIComponent(target)}`), total = Object.values(states).reduce((a, c) => a + c, 0);
    await pressed;
    if (mine !== turn) return;
    seen = now;
    const [tag, more] = standing(open, states);
    redraw(list, el("h2", {}, "작업"), total ? el("p", { className: "soft" }, tag, more && ` ${more}`, total > tasks.length && `. 최근 ${tasks.length}건만 보여 줍니다. 전체 ${total}건`) : "",
      tasks.length ? el("ul", { className: "list" }, tasks.map((t) => el("li", {}, el("a", { href: `#/t/${t.id}` },
        el("span", {}, clip(t.prompt, 200)), stateTag(t),
        el("span", { className: "soft" }, `${time(t.created_at)} 시작, ${["running", "waiting_approval"].includes(t.state) && stepName(t.step) ? `${stepName(t.step)} 단계, ` : ""}${WORKER[t.worker] ?? t.worker}, ${t.id}`)))))
        : el("p", {}, "아직 작업이 없습니다. 위에 첫 요청을 적어 보세요."));
  }
  // 이 입력 화면 하나에 열쇠 하나. 두 번 눌러도, 응답을 못 받고 다시 보내도 작업은 하나만 생긴다.
  const key = Array.from(crypto.getRandomValues(new Uint8Array(16)), (b) => b.toString(16).padStart(2, "0")).join("");
  const text = el("textarea", { id: "task", rows: 3, maxLength: 4000, required: true });
  const rules = el("section", { className: "sheet" });
  api(`/policy/projects/${encodeURIComponent(target)}`).then((p) => rules.replaceChildren(...policyView(target, p)))
    .catch((e) => rules.replaceChildren(el("h2", {}, "정책"), el("p", { className: "warn" }, e.message)));
  const pick = workerPick(workers), split = el("input", { type: "checkbox", checked: true });
  const form = el("form", { className: "sheet", onsubmit: (e) => {
    e.preventDefault();
    if (!text.value.trim()) { text.focus(); return; }
    const worker = pick.querySelector("input:checked").value, live = worker === "claude-api";
    if (live && !confirm("유료 Claude API를 호출합니다. 비용이 발생합니다. 시작할까요?")) return;
    once(form, async () => {
      const t = await api("/tasks", { method: "POST", headers: { "Idempotency-Key": key }, body: { target, task: text.value, worker, live, split: split.checked } });
      location.hash = `#/t/${t.id}`;
    });
  } },
  el("label", { htmlFor: "task" }, "무엇을 바꿀까요?"), text,
  pick, el("label", { className: "pick" }, split, el("span", {}, el("strong", {}, "큰 일이면 나눠서 함께 맡기기"),
    el("span", { className: "soft" }, "나눈 계획을 먼저 보여 드리고, 승인해야 시작합니다. 작은 일은 나누지 않습니다"))),
  el("div", { className: "row" }, el("button", { className: "main" }, "작업 시작")));
  await load();
  if (mine !== turn) return;
  app.replaceChildren(el("h1", {}, target), form, list, rules);
  follow(mine, load);
}

// ── 정책: 유효 규칙, 예외, 예상 판정 ──
const judgeTag = (v) => el("span", { className: `state ${JUDGE[v][1]}` }, JUDGE[v][0]);
const ruleRef = (j) => el("span", { className: "soft" }, ` 규칙 ${j.rule} v${j.version}`);
const findingItem = (f) => el("li", {}, el("code", {}, `${f.path}:${f.line}`), ` ${f.reason}: ${f.found}${f.use ? ` → ${f.use}` : ""}`, ruleRef(f));
const manualItem = (m) => el("li", {}, `직접 확인: ${m.title}. ${m.next}`, ruleRef(m));

function policyView(target, p) {
  const adopt = (name, d) => [el("dt", {}, name), el("dd", {}, d ? `${d.adopted ? "채택" : "채택 안 함"} (${d.decided_by}, ${d.on})` : "결정 기록 없음")];
  const path = el("input", { id: "path", maxLength: 500, required: true, placeholder: "예: web/theme.css" }), out = el("div", { "aria-live": "polite" });
  const form = el("form", { onsubmit: (e) => {
    e.preventDefault();
    once(form, async () => {
      const j = await api("/policy/explain", { method: "POST", body: { target, path: path.value.trim() } });
      out.replaceChildren(el("p", {}, judgeTag(j.verdict), ` ${j.reason}. ${j.next}`, ruleRef(j)),
        j.manual.length || j.advice.length ? el("ul", { className: "find" }, j.advice.map((a) => el("li", {}, a)), j.manual.map(manualItem)) : "");
    });
  } }, el("label", { htmlFor: "path" }, "이 파일을 쓰려고 하면?"), el("div", { className: "row" }, path, el("button", {}, "미리 판정")), out);
  return [el("h2", {}, `정책 ${p.version}`),
    el("dl", {}, adopt("공통 실행 기반", p.adoption.runtime), adopt("공통 디자인", p.adoption.design_system)), form,
    el("details", {}, el("summary", {}, `적용되는 규칙 ${p.rules.length}개`), el("ul", { className: "rules" }, p.rules.map((r) => el("li", {},
      el("strong", {}, r.title), judgeTag(r.effect), el("span", { className: "soft" }, `${r.id} v${r.version}, ${r.layer}`),
      el("span", {}, el("code", {}, (r.paths ?? r.files ?? []).join("  "))),
      r.exception && el("span", { className: "soft" }, `예외: ${r.exception.reason}. ${r.exception.approved_by} 승인, ${r.exception.expires}까지`))))),
    p.expired.length ? el("p", { className: "warn" }, `만료되어 적용하지 않는 예외: ${p.expired.map((e) => `${e.rule ?? e.setting} (${e.expires})`).join(", ")}`) : ""];
}

function showMissing(text) {
  app.replaceChildren(el("section", { className: "sheet" }, el("h1", {}, text), el("p", {}, el("a", { href: "#/" }, "프로젝트 목록으로"))));
}

// ── 화면: 실행 상세 ──
/** 이 단계의 [지금 유효한 결과, 앞 회차의 결과]. 재작업을 시작하면 앞 회차의 시험·검토 결과는 더는 현재 상태가 아니다. */
function rowOf(t, step) {
  const last = (name) => t.steps.filter((s) => s.step === name).at(-1);
  const s = last(step), test = last("test"), round = Math.max(0, ...t.steps.filter((x) => x.step !== "design").map((x) => x.round));  // 설계의 회차는 계획을 다시 세운 횟수다
  if (!s) return [null, null];
  const after = ["policy", "code_review", "req_review", "judge"].includes(step);
  const old = step !== "design" && (s.round < round || (after && (test?.status === "running" || (s.tree && test?.tree && s.tree !== test.tree))));
  return old ? [null, s] : [s, null];
}

const took = (s) => { const n = (new Date(s.ended_at) - new Date(s.started_at)) / 1000 - (s.wait_s ?? 0); return n < 1 ? "1초 미만" : span(n); };
/** [모양, 한 낱말, 설명] */
function resultOf(step, s, t) {
  const r = s.result;
  if (step === "policy") return r.passed ? ["pass", "통과", `규칙을 어긴 곳이 없습니다`] : ["no", "위반", `규칙을 어긴 곳 ${r.violation_count}건`];
  if (step === "judge") return [...{ approve: ["pass", "통과"], ask: ["hand", "사람 판단"], rework: ["no", "재작업"], review: ["dim", "다시 검토"], hold: ["no", "보류"], fail: ["no", "중단"] }[r.route], clip(r.why)];
  if (step === "test" && r.passed === null) return ["hand", "합친 뒤 확인", "이 일만으로는 가릴 수 없는 시험입니다"];
  if (step === "test") return r.passed ? ["pass", "통과", `모두 통과했습니다 (${took(s)})`] : ["no", "실패", `시험 종료 코드 ${r.exit_code}`];
  if (step.endsWith("_review")) return [{ pass: "pass", changes: "no", unknown: "dim" }[r.verdict], VERDICT[r.verdict], [r.findings.length ? `지적 ${r.findings.length}건.` : "", clip(r.summary)].join(" ").trim()];
  const changed = step === "implement" && rowOf(t, "test")[0]?.result?.changed;
  return ["pass", "완료", changed ? `바꾼 파일 ${changed.length}개 (${took(s)})` : `${took(s)} 걸림`];
}

function castOf(t, doing) {
  const a = t.pending_approvals[0], parts = t.goal?.items, part = t.goal?.goal;
  return STEPS.map(([step, name]) => {
    const [s, old] = rowOf(t, step), agent = AGENTS.includes(step);
    const row = (kind, word, what) => ({ step, name, kind, word, what, by: agent && BY[(s ?? old)?.worker], who: agent ? "agent" : step === "final" ? "me" : "auto" });
    if (part && ["design", "code_review", "req_review", "final"].includes(step)) return row("", "해당 없음", step === "design" ? "승인한 계획대로 합니다" : "합친 결과에서 한 번에 합니다");
    if (step === "design" && a?.step === "split") return row("you", "내 차례", "나눈 계획을 보고 결정하세요");
    if (step === "implement" && parts && !s) return row(...goal.making(t));  // 고치기 시작하기 전까지는 나눠 맡은 일들이 곧 구현이다
    if (step === "final") {
      if (t.state === "succeeded") return row("pass", "승인", "결과를 확정했습니다");
      if (t.reason === "final_rejected") return row("no", "거절", "결과를 확정하지 않았습니다");
      if (t.state === "running" && t.step === "final_approval" && !a) return row("run", "진행 중", "확정 단계를 처리하고 있습니다");
      return a?.kind === "final" && a.step !== "split" ? row("you", "내 차례", "결과를 보고 결정하세요") : row("", "대기", "");
    }
    if (!s) return t.verify_of && ["design", "implement"].includes(step) ? row("", "해당 없음", "이미 확정한 내용을 검증합니다")
      : step.endsWith("_review") && STEPS.some(([k]) => k.endsWith("_review") && rowOf(t, k)[0]?.status === "running") ? row("", "대기", "다른 검토 에이전트 다음 차례입니다")
      : row("", "대기", old?.result ? `${["cancelled", "failed"].includes(t.state) ? "" : "고친 뒤 다시 확인합니다. "}앞 회차: ${resultOf(step, old, t)[1]}` : "");
    if (s.status === "running") {
      if (a?.kind === "tool" && a.step === step) return row("you", "내 차례", `${a.subject} 쓰기를 기다립니다`);
      return t.state === "running" ? row("run", "진행 중", doing[step] || { test: "격리된 곳에서 시험을 돌립니다", judge: "두 검토 결과를 모읍니다" }[step] || (agent ? "요청을 읽고 있습니다" : "확인하고 있습니다"))
        : t.resume_at ? row("", "한도 대기", "한도가 풀리면 여기서부터 이어갑니다") : row("dim", "중단", "끝내지 못했습니다");
    }
    const [kind, word, what] = resultOf(step, s, t);
    return row(kind, word, s.round && step === "implement" ? `${s.round}번째 재작업. ${what}` : what);
  });
}

const GLYPH = { pass: "✓", no: "✕", you: "!", hand: "!", run: "▶", dim: "–" };
const WHO = { agent: "에이전트", auto: "엔진", me: "나" };
const castView = (cast) => el("ol", { className: "cast" }, cast.map((c, i) => el("li", { className: `${c.who} ${c.kind}${c.step.endsWith("_review") ? " fork" : ""}` },
  el("span", { className: "mark", "aria-hidden": "true" }, GLYPH[c.kind] ?? String(i + 1)),
  el("span", { className: "who" }, c.name, el("small", {}, c.by || WHO[c.who])),
  el("span", { className: `state ${{ pass: "good", no: "bad", you: "wait", hand: "wait" }[c.kind] ?? ""}` }, c.word),
  c.what && el("span", { className: "soft what" }, c.what))));

/** 지휘석의 두 문장: 무슨 일이 일어나고 있나, 내가 할 일은 무엇인가 */
function brief(t, cast) {
  const a = t.pending_approvals[0], now = cast.filter((c) => c.kind === "run"), free = "지금 결정할 일은 없습니다.";
  const told = goal?.brief(t, a, free);
  if (told) return told;
  if (t.state === "waiting_approval" && a) return a.kind === "tool" ? [`${STEP[a.step]} 에이전트가 파일을 쓰려고 허락을 기다립니다`, "내용을 보고 승인하거나 거절하세요."]
    : ["결과를 확정할지 결정하세요", a.summary.goal?.left.length ? `일부만 끝난 결과입니다. 빠진 일: ${a.summary.goal.left.join(", ")}` : cast.find((c) => c.step === "judge").kind === "hand" ? "풀리지 않은 검토 의견이 있어 사람의 판단이 필요합니다." : "시험, 정책 검사, 두 검토를 통과했습니다."];
  if (t.state === "queued") return ["앞선 작업이 끝나기를 기다립니다", "차례가 오면 바로 시작합니다. 앞선 작업이 결정을 기다리고 있으면 첫 화면의 '결정할 일'에 나옵니다."];
  if (t.resume_at) return ["구독 한도가 풀리기를 기다립니다", `${clock(t.resume_at)}에 하던 곳부터 스스로 이어갑니다. ${free}`];
  if (t.state === "stopped") return ["작업이 멈췄습니다", because(t.reason === "cost_unknown" && !t.budget?.unknown.length ? "cost_settled" : t.reason, "재개하거나 취소하세요")];
  if (t.state === "succeeded") return t.side_effects.some((s) => s.key === "commit" && s.status === "done") ? ["결과를 확정했습니다", "로컬 커밋과 태그를 만들었습니다."] : ["작업을 마쳤습니다", ""];
  if (t.state === "cancelled" || t.state === "failed") return [t.state === "failed" ? "작업이 실패로 끝났습니다" : "작업을 끝냈습니다", because(t.reason, "")];
  if (now.length > 1) return ["두 검토 에이전트가 동시에 결과를 확인하고 있습니다", free];
  if (!now.length) return ["다음 단계를 준비하고 있습니다", free];
  return [now[0].who === "agent" ? `${now[0].name} 에이전트가 일하고 있습니다` : `${now[0].name} 단계를 진행하고 있습니다`, free];
}

function diffView(text) {
  return el("pre", { tabIndex: 0, "aria-label": "변경 내용" }, text.split("\n").map((ln) => {
    const kind = /^(\+\+\+|---|diff |index |new file|deleted)/.test(ln) ? "at" : ln[0] === "+" ? "add" : ln[0] === "-" ? "del" : ln.startsWith("@@") ? "at" : "";
    return el("span", { className: kind }, ln || " ");
  }));
}

function reviewView(r, ago) {
  return el("div", { className: "review" },
    el("div", { className: "row" }, el("strong", {}, `${STEP[r.role]}${ago}`),
      el("span", { className: `state ${{ pass: "good", changes: "bad", unknown: "wait" }[r.verdict]}` }, VERDICT[r.verdict])),
    r.summary && el("p", {}, r.summary),
    (r.findings.length || r.unverified.length) ? el("ul", { className: "find" },
      r.findings.map((f) => el("li", {}, el("code", {}, f.path + (f.line ? `:${f.line}` : "")), !f.located && " (없는 위치)", ` ${f.note}`, el("span", { className: "soft" }, ` 심각도 ${{ high: "높음", medium: "보통", low: "낮음" }[f.severity]}`))),
      r.unverified.map((u) => el("li", { className: "soft" }, `확인 못 함: ${u}`))) : null);
}

const PROBE = { confirmed: "문제가 재현됨", refuted: "재현되지 않음", invalid: "재현 시험을 쓸 수 없음" };
function judgeView(j) {
  const probed = j.findings.filter((f) => f.probe);
  return el("div", { className: "review" }, el("p", {}, el("strong", {}, "통합 판정"), ` ${j.why}.`, j.used ? ` 재작업 ${j.used}회를 거쳤습니다.` : ""),
    probed.length ? el("ul", { className: "find" }, probed.map((f) => el("li", {}, el("code", {}, `${f.path}:${f.line}`), ` ${PROBE[f.probe.outcome]}`))) : null);
}

// ── 검증 상태: 확정한 결과물이 지금도 검증한 그대로인지 ──
const TRUST = { pass: ["통과", "good"], fail: ["실패", "bad"], unverified: ["미검증", "wait"], changed: ["평가 후 변경", "bad"] };
function trustView(e, t, verify) {
  return el("section", { className: "sheet" }, el("h2", {}, "검증 상태"),
    el("p", {}, el("span", { className: `state ${e.ready ? "good" : "wait"}` }, e.ready ? "릴리스 준비 완료" : "릴리스 준비 안 됨"), e.ready ? "" : ` ${e.note.split(": ").slice(1).join(": ")}`),
    e.verified_by ? el("p", {}, "지금 내용은 ", el("a", { href: `#/t/${e.verified_by}` }, `작업 ${e.verified_by}`), "에서 새로 검증했습니다.") : "",
    el("ul", { className: "rules" }, e.items.map((i) => el("li", {}, el("strong", {}, i.title), el("span", { className: `state ${TRUST[i.status][1]}` }, TRUST[i.status][0]),
      el("span", { className: "soft" }, i.note, typeof i.original === "boolean" ? `. 원문 해시 ${i.original ? "일치" : "다름"}, 내용 검증 ${i.content ? "통과" : "실패"}` : "", i.required ? "" : ". 필수 아님")))),
    e.items.some((i) => i.status === "changed") ? [el("p", {}, `다시 검증하면 시험부터 새로 돌리고, 검토는 ${t.worker_title}에 맡깁니다.`), el("button", { type: "button", className: "main", onclick: verify }, "지금 내용으로 다시 검증")] : "");
}

// ── 원격 빌드: 계획을 보여 주고, 승인해야 한 번 보낸다 ──
const REMOTE = {
  planned: ["승인 대기", "wait"], checking: ["보내기 전 확인 중", ""], sending: ["외부 실행을 찾는 중", ""], running: ["원격 실행 중", ""],
  cancel_requested: ["취소 요청함", "wait"], collecting: ["결과 확인 중", ""], unknown: ["미확인", "wait"], passed: ["통과", "good"], failed: ["실패", "bad"],
  rejected: ["결과 거부", "bad"], refused: ["보내지 않음", "bad"], cancelled: ["취소됨", ""], abandoned: ["닫음", ""],
};
const REMOTE_NOTE = {
  cancel_requested: "취소를 요청했습니다. 원격에서 멈춘 것을 확인하면 '취소됨'으로 바뀝니다.",
  unknown: "외부에 실행이 생겼는지 알 수 없어 다시 보내지 않습니다.", passed: "산출물의 이름, 크기, 해시를 확인했습니다. 서명하지 않은 파일이며 실행하지 않았습니다.",
};
const REMOTE_BUSY = ["checking", "sending", "running", "cancel_requested", "collecting"];
function remoteView(data, plan, act) {
  const r = data.runs[0], open = r && ["planned", "unknown", ...REMOTE_BUSY].includes(r.state);
  const button = (verb, text, className = "") => el("button", { type: "button", className, onclick: () => act(r, verb) }, text);
  return el("section", { className: "sheet stack" }, el("h2", {}, "원격 빌드"),
    data.mode === "mock" ? el("p", { className: "soft" }, "모의 원격입니다. 외부로 아무것도 보내지 않으며, 결과는 검증 근거가 되지 않습니다.") : "",
    r ? [
      el("p", {}, el("span", { className: `state ${REMOTE[r.state][1]}` }, REMOTE[r.state][0]), ` ${r.contract.runner}, 시도 ${r.contract.attempt}`),
      REMOTE_NOTE[r.state] ? el("p", {}, REMOTE_NOTE[r.state]) : "", r.detail ? el("p", { className: "warn" }, r.detail) : "",
      el("dl", {}, el("dt", {}, "저장소"), el("dd", {}, r.contract.repo), el("dt", {}, "커밋"), el("dd", {}, el("code", {}, r.contract.commit.slice(0, 12))),
        r.external_id ? [el("dt", {}, "외부 실행"), el("dd", {}, `${r.external_id} (시도 ${r.external_attempt})`)] : [],
        r.result ? [el("dt", {}, "러너"), el("dd", {}, r.result.runner.os)] : []),
      r.result?.files.length ? el("ul", { className: "find" }, r.result.files.map((f) => el("li", {}, el("code", {}, f.name), ` ${f.size}바이트 `, el("code", {}, f.sha256.slice(0, 12))))) : "",
      r.state === "planned" ? el("dl", {}, el("dt", {}, "보낼 것"), el("dd", {}, r.sends.join(", ")), el("dt", {}, "보내지 않는 것"), el("dd", {}, r.never.join(", ")),
        el("dt", {}, "자원"), el("dd", {}, r.resources), el("dt", {}, "권한"), el("dd", {}, r.permissions)) : "",
      el("div", { className: "row" }, r.state === "planned" ? [button("approve", r.mode === "live" ? "승인하고 보내기" : "승인하고 모의 실행", "main"), button("cancel", "계획 취소")] : "",
        r.state === "running" ? button("cancel", "원격 실행 취소 요청", "stop") : "",
        r.state === "unknown" ? [button("check", "다시 찾기", "main"), button("abandon", "직접 확인했으니 닫기")] : "")] : "",
    !open && data.available ? el("div", { className: "row" }, data.profiles.map((p) => el("button", { type: "button", onclick: () => plan(p) }, `${p} 빌드 계획`))) : "");
}

const span = (s) => s < 60 ? `${Math.round(s)}초` : s < 3600 ? `${Math.floor(s / 60)}분 ${Math.round(s % 60)}초` : `${Math.floor(s / 3600)}시간 ${Math.floor(s % 3600 / 60)}분`;

function askView(a, done) {
  const s = a.summary, tool = a.kind === "tool", split = a.step === "split";
  const reason = el("textarea", { id: "reason", rows: 2, maxLength: 500, placeholder: "예: 이 파일은 수정 대상이 아닙니다" });
  const box = el("div", { className: "act" });
  const send = (verb) => once(box, async () => {
    try {
      const r = await api(`/approvals/${a.id}/${verb}`, { method: "POST", body: verb !== "approve" ? { reason: reason.value.trim() } : undefined });
      toast(r.duplicate ? "이미 같은 결정이 기록되어 있습니다" : { deny: "거절했습니다", rework: "고쳐서 다시 올리도록 요청했습니다", approve: "승인했습니다" }[verb]);
    } catch (e) {
      toast({ 409: e.message, 410: "지난 요청이라 처리하지 않았습니다. 새 요청을 확인하세요" }[e.status] ?? e.message);
    }
    await done();
  });
  const deny = el("button", { className: "stop", type: "button", disabled: true, onclick: () => send("deny") }, "거절");
  const left = s.judge ? s.judge.limit - s.judge.used : 0, blocked = s.judge?.final_gate === "strict" && s.judge.unresolved.length > 0;
  const rework = left > 0 && el("button", { type: "button", disabled: true, onclick: () => send("rework") }, `고쳐서 다시 (${left}회 남음)`);
  reason.addEventListener("input", () => { deny.disabled = !reason.value.trim(); if (rework) rework.disabled = deny.disabled; });
  box.append(el("div", {}, el("label", { htmlFor: "reason" }, rework ? "거절하거나 다시 고치게 하려면 사유를 적으세요" : "거절하려면 사유를 적으세요"), reason),
    el("div", { className: "row" }, el("button", { className: "main", type: "button", disabled: blocked, onclick: () => send("approve") }, "승인"), rework, deny),
    blocked ? el("p", { className: "warn" }, "정책이 풀리지 않은 검토가 있는 결과의 승인을 막고 있습니다.") : "");
  return el("section", { className: "sheet ask", "aria-label": "승인 요청" },
    el("h2", {}, tool ? `${a.item ? `${a.item}: ` : ""}파일 쓰기를 승인할까요?` : split ? "이렇게 나눠서 할까요?" : s.goal?.left.length ? "끝난 일만 확정할까요?" : "이 결과를 확정할까요?"),
    split ? [goal.planView(s.plan), el("p", { className: "soft" }, "이 승인은 계획에 대한 것입니다. 파일 쓰기는 지금처럼 하나씩 묻고, 합친 결과는 마지막에 다시 묻습니다."), el("ul", { className: "find soft" }, s.unverified.map((u) => el("li", {}, u)))] :
    tool ? [
      el("p", {}, el("code", {}, a.subject), ` 파일에 ${s.lines}줄을 씁니다.`, a.expires_at && ` ${time(a.expires_at)}까지 답이 없으면 거절로 처리합니다.`),
      s.policy && el("p", { className: "soft" }, `${s.policy.reason}. ${s.policy.next}`, ruleRef(s.policy)),
      s.policy?.notes.length ? el("ul", { className: "warn" }, s.policy.notes.map(findingItem)) : null,
      el("pre", { tabIndex: 0, "aria-label": "쓸 내용" }, s.preview), s.truncated && el("p", { className: "soft" }, "내용이 길어 앞부분만 보여 줍니다.")]
    : [
      s.warnings?.length ? el("ul", { className: "warn" }, s.warnings.map((w) => el("li", {}, w))) : null,
      el("p", {}, `시험은 ${s.test.passed ? "통과했습니다" : "실패했습니다"}. 승인하면 로컬 커밋과 태그를 하나씩 만듭니다. 기본 브랜치에는 병합하지 않습니다.`),
      s.goal ? el("ul", { className: "find" }, s.goal.items.map((i) => el("li", {}, el("strong", {}, i.id), ` ${i.state === "done" ? "들어 있음" : "빠짐"}. ${i.criterion}`))) : null,
      s.policy?.manual.length ? el("ul", { className: "warn" }, s.policy.manual.map(manualItem)) : null,
      el("div", {}, s.judge ? judgeView(s.judge) : null, (s.reviews ?? []).map((r) => reviewView(r, ""))),
      el("div", {}, el("p", {}, `바뀐 파일: ${s.files.join(", ")}`), diffView(s.diff)),
      el("ul", { className: "find soft" }, s.unverified.map((u) => el("li", {}, u)))],
    box);
}

const KIND = {
  state: "상태", step_started: "단계 시작", step_done: "단계 완료", started: "세션 시작", message: "메시지", tool_request: "도구 요청",
  tool_result: "도구 결과", approval_needed: "승인 요청", approval_decided: "승인 결정", approval_void: "요청 무효", approval_expired: "승인 만료",
  approval_auto_denied: "자동 거부", approval_auto_allowed: "자동 승인", policy_pinned: "정책 고정", policy_result: "정책 검사", usage: "사용량", completed: "답변", failed: "오류", test_result: "시험 결과", review_result: "검토 결과",
  final_approval_requested: "최종 승인", side_effect: "Git 기록", session_gap: "기록 누락", result_changed: "결과 변경", recovery: "복구",
  judge_result: "통합 판정", plan: "수정 계획", step_reused: "결과 재사용", reconciled: "이어가기 대조", late_result: "늦은 결과",
  remote_planned: "원격 계획", remote_state: "원격 상태", remote_update: "원격 진행", remote_lost: "응답 유실", remote_unreachable: "원격 연결 끊김",
  usage_limit: "한도 도달", usage_limit_cleared: "한도 풀림", worker_switched: "워커 전환", budget_alert: "예산 경보", budget_wait: "예산 차례 기다림", cost_settled: "비용 확인", evidence_written: "증거 목록", evidence_failed: "증거 실패",
  plan_ready: "나눈 계획", plan_rejected: "계획 거절", part_started: "일 맡김", merged: "합치기", merge_conflict: "합치다 부딪힘", session_restarted: "새 세션으로 다시", cleaned: "폴더 정리",
  retry: "다시 시도", approval_reused: "앞선 답 재사용", cleanup_failed: "정리 실패",
};
const VOID = {
  paused: "작업을 멈춰 무효", cancelled: "작업을 취소해 무효", server_restart: "서버가 다시 시작되어 무효", callback_lost: "묻던 실행이 끊겨 무효", superseded: "새 요청으로 바뀜",
  policy_changed: "정책이 바뀌어 무효", policy_changed_before_use: "정책이 바뀌어 무효",
};
const tokens = (k) => `토큰 입력 ${(k.input_tokens ?? 0).toLocaleString()}, 출력 ${(k.output_tokens ?? 0).toLocaleString()}`;
const usedBy = (r) => `호출 ${r.calls}회, ${r.tokens_unknown === r.calls ? "토큰 미확인" : `${tokens(r.tokens)}${r.tokens_unknown ? ` + 미확인 ${r.tokens_unknown}회분` : ""}`}`;
function describe(e) {
  const d = e.data;
  switch (e.kind) {
    case "plan_ready": return `일 ${d.items.length}개: ${d.items.map((i) => i.id).join(", ")}`;
    case "plan_rejected": return `${d.problems[0]}${d.problems.length > 1 ? ` 외 ${d.problems.length - 1}건` : ""}${d.again ? ". 다시 세웁니다" : ""}`;
    case "part_started": return `${d.item}${d.again ? " 다시" : ""} (작업 ${d.task})`;
    case "merged": return `${d.items.join(", ")}${d.left.length ? `. 빠진 일: ${d.left.join(", ")}` : ""}`;
    case "merge_conflict": return `${d.item}: ${d.paths.join(", ")}`;
    case "state": return d.resume_at ? `한도 대기: ${clock(d.resume_at)}에 자동 재개` : `${STATE[d.to]?.[0] ?? d.to}${because(d.reason, "") ? `: ${because(d.reason)}` : ""}`;
    case "step_done": return "완료";
    case "completed": return e.step.endsWith("_review") ? "검토 답변을 받았습니다" : d.result;
    case "step_started": return d.round ? `${d.round}번째 재작업` : "시작";
    case "started": return d.resumed ? "이전 세션을 이어서 시작" : "새 세션";
    case "message": return d.text;
    case "tool_request": return `${d.tool} ${d.path ?? "(허용되지 않는 경로)"}`;
    case "tool_result": return d.ok ? "성공" : `거부 또는 실패: ${d.detail}`;
    case "approval_needed": return `${d.path} 쓰기`;
    case "judge_result": case "plan": return d.why.split("\n")[0];
    case "budget_alert": return `${d.scope} 예산 ${d.limit_usd} USD의 ${Math.round(100 * d.spent_usd / d.limit_usd)}%를 썼습니다`;
    case "cost_settled": return `${usd(d.cost_usd)} (직접 확인한 금액)`;
    case "remote_planned": return `${d.repo} ${d.commit.slice(0, 12)}`;
    case "remote_state": return `${REMOTE[d.to][0]}${d.detail ? `: ${d.detail}` : ""}`;
    case "remote_update": return `외부 실행 ${d.external_id} ${d.status}${d.conclusion ? ` (${d.conclusion})` : ""}`;
    case "evidence_written": return `sha256 ${d.sha256.slice(0, 12)}`;
    case "reconciled": return `끝난 단계 ${d.reused.length}개 확인`;
    case "approval_decided": return `${{ approved: "승인", denied: "거절", rework: "재작업 요청" }[d.decision]}${d.reason ? `: ${d.reason}` : ""}`;
    case "usage_limit": return `${WORKER[d.worker]}: ${d.detail}${d.until ? `. ${clock(d.until)}에 풀립니다` : ""}`;
    case "usage_limit_cleared": return `${WORKER[d.worker]}: ${d.why === "user" ? "사람이 지금 다시 해 보라고 했습니다" : "다시 답을 받았습니다"}`;
    case "worker_switched": return `${WORKER[d.from]}에서 ${WORKER[d.to]}로. ${d.why}`;
    case "usage": return d.source === "plan" ? `구독 사용${d.tokens ? ` (${tokens(d.tokens)})` : d.note ? `. ${d.note}` : ""}` : `${usd(d.cost_usd, d.cost_usd === null)} (${SOURCE[d.source] ?? d.source})`;
    case "test_result": return d.passed === null ? "이 일만으로는 가릴 수 없어 합친 뒤에 확인" : d.passed ? "통과" : `실패(종료 코드 ${d.exit_code})`;
    case "approval_auto_denied": case "approval_auto_allowed": return `${d.path}: ${d.reason}${d.rule ? ` (규칙 ${d.rule})` : ""}`;
    case "approval_reused": return `${d.path}: ${d.decision === "allow" ? "승인" : "거부"}`;
    case "approval_void": return VOID[d.reason] ?? because(d.reason, d.reason);
    case "policy_pinned": return `${d.from && d.from !== d.version ? `${d.from} → ` : ""}${d.version}${d.voided.length ? `, 이전 승인 ${d.voided.length}건 무효` : ""}`;
    case "policy_result": return d.passed ? "통과" : `위반 ${d.violation_count}건`;
    case "review_result": return `${VERDICT[d.verdict]}${d.summary ? `: ${d.summary}` : ""}`;
    case "side_effect": return `${{ tag: "태그", part: "맡은 일의 결과" }[d.key] ?? "커밋"} ${d.status === "withdrawn" ? "취소" : d.status === "done" ? `완료 ${d.result.slice(0, 12)}` : "준비"}`;
    default: return d.error ?? d.result ?? d.note ?? d.reason ?? "";
  }
}

async function showTask(id) {
  const mine = turn;
  let t = await readTask(id);
  if (mine !== turn) return;
  let asked = null, over = false, shown = null;
  const doing = {};  // 단계별로 에이전트가 마지막으로 한 일. 이벤트에서만 얻는다
  const head = el("div"), desk = el("div", { className: "stack" }), cast = el("section", { className: "sheet cast-box", "aria-label": "진행 단계" });
  const ask = el("div", { className: "ask-box" }), results = el("div", { className: "stack results" }), cost = el("div", { className: "stack cost-box" });
  const log = el("ol", { id: "log", tabIndex: 0, "aria-label": "실시간 기록" });
  app.replaceChildren(head, desk, el("div", { className: "two" },
    el("div", { className: "stack" }, ask, results, el("section", { className: "sheet log-box" }, el("h2", {}, "실시간 기록"), log)),
    el("div", { className: "stack" }, cast, cost)));

  const act = (verb, body) => () => once(desk, async () => {
    await api(`/tasks/${id}/${verb}`, { method: "POST", body });
    await refresh();
  });

  function render() {
    const active = ["queued", "running", "waiting_approval"].includes(t.state), title = clip(t.prompt);
    const final = t.pending_approvals[0]?.kind === "final", rows = castOf(t, doing), b = brief(t, rows), u = t.usage, free = u.cost_usd === null && !u.cost_unknown;
    const waits = Boolean(t.resume_at), need = t.state === "stopped" && !waits || t.state === "waiting_approval";
    document.title = `${need ? "(결정 필요) " : ""}${title} - HackNyang MAO`;
    const count = rows.filter((c) => c.word !== "해당 없음"), past = count.filter((c) => ["pass", "no", "hand"].includes(c.kind)).length;
    redraw(head,
      el("p", { className: "soft" }, el("a", { href: `#/p/${encodeURIComponent(t.target)}` }, t.target), ` 작업 ${t.id}, ${t.worker_title}${t.mode === "stub" ? ", 시험용 대역" : ""}${t.policy_version ? `, 정책 ${t.policy_version}` : ""}`, t.verify_of ? [", ", el("a", { href: `#/t/${t.verify_of}` }, `작업 ${t.verify_of}`), "의 재검증"] : "", t.goal?.goal ? [", ", el("a", { href: `#/t/${t.goal.goal}` }, `목표 작업 ${t.goal.goal}`), `에서 나눠 맡은 일 ${t.goal.item}`] : "",
        ", ", el("a", { href: active || t.state === "stopped" ? "#/office" : `#/office/${t.id}` }, active || t.state === "stopped" ? "사무실에서 보기" : "사무실에서 다시 보기")),
      el("h1", {}, title), title !== t.prompt.trim() ? full : "");
    redraw(desk, band("h2", b[0], b[1],
      el("div", { className: "track", role: "img", "aria-label": `${count.length}단계 중 ${past}단계 끝남` }, count.map((c) => el("i", { className: c.kind }))),
      el("p", { className: "soft" }, stateTag(t), ` ${count.length}단계 중 ${past}단계 끝남${t.metrics.reworks ? `, 재작업 ${t.metrics.reworks}회` : ""}${u.calls ? `, ${free ? "" : "비용 "}${usd(u.cost_usd, u.cost_unknown)} (${u.sources.map((s) => SOURCE[s] ?? s).join(", ")})` : ""}`),
      t.leftover ? el("div", { className: "row" }, el("button", { type: "button", onclick: act("clean") }, "남겨 둔 작업 폴더 지우기")) : "",
      (active || t.state === "stopped") && !t.goal?.goal ? el("div", { className: "row" },
        t.state === "stopped" && !t.goal?.partial && t.goal?.items?.some((i) => i.state === "done") && t.goal.items.some((i) => i.state !== "done")
          && el("button", { type: "button", onclick: act("resume", { partial: true, live: t.billing === "api" }) }, "끝난 일만 모아 확인받기"),
        t.state === "stopped" && el("button", { type: "button", className: waits ? "" : "main", onclick: () => {
          const live = t.billing === "api";
          if (live && !confirm("유료 Claude API 호출을 이어갑니다. 비용이 발생합니다. 재개할까요?")) return;
          act("resume", { live })();
        } }, waits ? "지금 재개" : "재개"),
        t.state === "stopped" && t.billing === "plan" && others.filter((w) => w.key !== t.worker).map((w) => el("button", { type: "button", onclick: act("resume", { worker: w.key }) }, `${w.title}에 이어서 맡기기`)),
        waits && el("button", { type: "button", onclick: act("pause") }, "자동 재개 끄기"),
        active && !final && el("button", { type: "button", onclick: act("pause") }, "멈춤"),
        el("button", { type: "button", className: "stop", onclick: () => {
          if (confirm("취소한 작업은 재개할 수 없습니다. 취소할까요?")) act("cancel")();
        } }, "작업 취소")) : ""),
    !t.policy_current && (active || t.state === "stopped") ? el("p", { className: "warn" }, "시작한 뒤 정책이 바뀌었습니다. 다음 변경 전에 새 정책으로 다시 확인하며, 이전 승인은 무효가 될 수 있습니다.") : "",
    t.last_error && ["stopped", "failed", "cancelled"].includes(t.state) ? el("p", { className: waits ? "soft" : "warn" }, t.last_error.replace(/^[a-z_]+: /, "")) : "");
    if (said.textContent !== b.join(" ")) said.textContent = b.join(" ");
    cast.replaceChildren(el("h2", {}, active ? "누가 무엇을 하고 있나" : "누가 무엇을 했나"), castView(rows));
    const a = t.pending_approvals[0] ?? t.goal?.asks?.[0] ?? null;
    if (t.state !== shown) { shown = t.state; refreshTrust(); refreshOthers(); }
    if (a?.id !== asked) { asked = a?.id; ask.replaceChildren(a ? askView(a, refresh) : ""); }  // 적던 사유를 지우지 않게 요청이 바뀔 때만
    sideView();
  }
  const full = el("details", {}, el("summary", {}, "요청 전체 보기"), el("p", { className: "full" }, t.prompt));
  const said = el("p", { className: "hn-sr", role: "status" });  // 화면 읽기 프로그램에는 바뀐 문장만 한 번 알린다
  head.after(said);

  async function sideView() {
    const test = t.steps.filter((s) => s.step === "test" && s.result).at(-1);
    const reviews = ["code_review", "req_review"].map((k) => t.steps.filter((s) => s.step === k && s.result).at(-1)).filter(Boolean);
    const plans = t.steps.filter((s) => s.step === "plan" && s.result).map((s) => s.result);
    const broken = t.steps.filter((s) => s.step === "policy" && s.result && !s.result.passed).at(-1);
    const u = t.usage, ended = !t.pending_approvals.length, ago = (s) => rowOf(t, s.step)[0] === s ? "" : " (앞 회차)";  // 보여 주는 그 결과가 지금 유효한 결과인가
    const refs = Object.fromEntries(t.side_effects.filter((s) => s.status === "done").map((s) => [s.key, s.result]));
    const b = t.budget, m = t.metrics;
    redraw(results,
      refs.commit ? el("section", { className: "sheet" }, el("h2", {}, "확정된 결과"), el("dl", {}, el("dt", {}, "커밋"), el("dd", {}, el("code", {}, refs.commit.slice(0, 12))),
        el("dt", {}, "브랜치"), el("dd", {}, el("code", {}, `hn/${t.id}`)), refs.tag && el("dt", {}, "태그"), refs.tag && el("dd", {}, el("code", {}, `hn-${t.id}`)))) : "",
      t.goal?.items ? goal.goalView(t.goal) : "", trustBox, remoteBox,
      plans.length ? el("section", { className: "sheet" }, el("h2", {}, `재작업 ${plans.length}/${plans.at(-1).limit}회`), el("ol", { className: "find" }, plans.map((p) =>
        el("li", {}, p.why, el("span", { className: "soft" }, ` 추가 호출 ${p.extra_calls}회, 설계는 그대로 사용`))))) : "",
      broken ? el("section", { className: "sheet" }, el("h2", {}, `정책 위반${ago(broken)}`), el("ul", { className: "find" }, broken.result.violations.map(findingItem)), el("p", { className: "soft" }, broken.result.violations[0].next)) : "",
      ended && reviews.length ? el("section", { className: "sheet" }, el("h2", {}, "검토"), reviews.map((s) => reviewView(s.result, ago(s)))) : "",
      test ? el("section", { className: "sheet" }, el("h2", {}, `시험 ${test.result.passed ? "통과" : test.result.passed === null ? "결과는 합친 뒤에 확인" : "실패"}${ago(test)}`), el("pre", { tabIndex: 0, "aria-label": "시험 출력" }, test.result.output.trim())) : "",
      diffBox);
    cost.replaceChildren(
      el("section", { className: "sheet" }, el("h2", {}, "사용량과 비용"), u.calls ? el("dl", {},
        el("dt", {}, "합계"), el("dd", {}, usd(u.cost_usd, u.cost_unknown)),
        el("dt", {}, "출처"), el("dd", {}, u.sources.map((s) => SOURCE[s] ?? s).join(", ")),
        el("dt", {}, "사용량"), el("dd", {}, usedBy(u)),
        Object.entries(u.by_step).flatMap(([step, r]) => [el("dt", {}, STEP[step] ?? step), el("dd", {}, `${span(m.role_s[step] ?? 0)}, ${usedBy(r)}${u.cost_usd === null && !u.cost_unknown ? "" : `, ${usd(r.cost_usd, r.cost_unknown)}`}`)]),
        Object.keys(u.by_worker).length > 1 ? Object.entries(u.by_worker).flatMap(([w, r]) => [el("dt", {}, WORKER[w] ?? w), el("dd", {}, usedBy(r))]) : []) : el("p", { className: "soft" }, "아직 호출이 없습니다."),
        (b?.scopes ?? []).map((s) => el("p", { className: s.alert ? "warn" : "soft" }, `${s.scope} 예산 ${s.limit_usd} USD 중 ${s.spent_usd.toFixed(4)} USD 사용${s.reserved_usd ? `, ${s.reserved_usd.toFixed(2)} USD 예약` : ""}`)),
        (b?.unknown ?? []).map((c) => el("p", { className: "warn" }, `${STEP[c.step] ?? c.step} 호출의 비용을 받지 못했습니다. 사용액을 확인한 뒤 터미널에서 적으세요: `, el("code", {}, `hnctl settle ${c.id} --usd 금액`)))),
      el("section", { className: "sheet" }, el("h2", {}, "시간"), el("dl", {}, el("dt", {}, "경과"), el("dd", {}, span(m.elapsed_s)),
        el("dt", {}, "실행"), el("dd", {}, span(m.active_s)), el("dt", {}, "승인 대기"), el("dd", {}, span(m.approval_wait_s)),
        m.limit_wait_s ? [el("dt", {}, "한도 대기"), el("dd", {}, span(m.limit_wait_s))] : [], m.stopped_s ? [el("dt", {}, "멈춤"), el("dd", {}, span(m.stopped_s))] : [], el("dt", {}, "사람의 개입"), el("dd", {}, `${m.interventions_total}회`))));
    const old = test && ago(test), want = `${test?.tree} ${t.state}${old}`;  // 같은 내용이라도 최종 승인 요청은 나중에 생기므로 상태가 바뀌면 다시 읽는다
    if (ended && test && diffBox.dataset.want !== want) {
      diffBox.dataset.want = want;
      try {
        const finals = (await api(`/tasks/${id}/approvals?all=true`)).filter((a) => a.kind === "final" && a.step !== "split"), same = finals.filter((a) => a.summary.tree === test.tree).at(-1);
        if (diffBox.dataset.want !== want) return;  // 기다리는 사이 더 새로운 결과가 나왔다
        const f = same ?? finals.at(-1);
        redraw(diffBox, f && [el("summary", {}, `변경 내용${same ? old : " (앞 회차)"}: ${f.summary.files.join(", ")}`), diffView(f.summary.diff)]);
        diffBox.hidden = !f;
      } catch (e) {
        if (diffBox.dataset.want !== want) return;
        delete diffBox.dataset.want;  // 다음 갱신 때 다시 읽는다
        diffBox.replaceChildren(el("summary", {}, "변경 내용을 읽지 못했습니다"), el("p", { className: "warn" }, e.message));
        diffBox.hidden = false;
      }
    }
  }
  let others = [];  // 멈춘 작업을 이어받을 수 있는 다른 구독 워커
  async function refreshOthers() {
    if (t.state !== "stopped" || t.billing !== "plan") return;
    try { others = (await api("/workers")).filter((w) => w.billing === "plan" && w.ready && !w.limit && w.key !== t.worker); } catch { others = []; }
    await pressed;
    if (!over) render();
  }
  const trustBox = el("div", { className: "stack" });
  async function refreshTrust() {
    if (t.state !== "succeeded" || t.goal?.goal) return;  // 나눠 맡은 일은 목표에서 확인한다
    try {
      const e = await api(`/tasks/${id}/evidence`);
      await pressed;
      trustBox.replaceChildren(trustView(e, t, () => once(trustBox, async () => {
        const live = t.billing === "api";
        if (live && !confirm("유료 Claude API로 다시 검토합니다. 비용이 발생합니다. 검증할까요?")) return;
        location.hash = `#/t/${(await api(`/tasks/${id}/verify`, { method: "POST", body: { live } })).id}`;
      })));
    } catch (e) { trustBox.replaceChildren(unread("검증 상태", e, refreshTrust)); }
    refreshRemote();  // 위의 내용이 자리를 잡은 뒤에. 버튼이 밀려나 다른 것을 누르지 않게
  }
  const remoteBox = el("div", { className: "stack" });
  async function refreshRemote() {
    let data;
    try { data = await api(`/tasks/${id}/remote`); } catch (e) {
      if (!over) remoteBox.replaceChildren(unread("원격 빌드", e, refreshRemote));
      return;
    }
    await pressed;
    if (over || !(data.available || data.runs.length)) return;
    const then = (work) => once(remoteBox, async () => { try { await work(); } finally { await refreshRemote(); } });
    redraw(remoteBox, remoteView(data, (profile) => then(() => api(`/tasks/${id}/remote`, { method: "POST", body: { profile } })),
      (r, verb) => then(() => api(`/remote/${r.id}/${verb}`, { method: "POST" }))));
    if (REMOTE_BUSY.includes(data.runs[0]?.state)) setTimeout(() => { if (!over) refreshRemote(); }, 1000);
    else if (shownRemote && shownRemote !== data.runs[0]?.state) { shownRemote = null; refreshTrust(); }
    shownRemote = data.runs[0]?.state ?? null;
  }
  let shownRemote = null;
  const diffBox = el("details", { className: "sheet", hidden: true });

  let queued = null, again = null;
  function refresh() {  // 이벤트가 몰려 와도 조회는 한 번씩만
    queued ??= new Promise((r) => setTimeout(r, 60)).then(async () => {
      queued = null;
      if (over) return;
      let got;
      try { got = await readTask(id); } catch (e) {  // 마지막 이벤트의 조회가 실패하면 고쳐 줄 다음 이벤트가 없다
        clearTimeout(again);
        if (!over && (!e.status || e.status >= 500)) again = setTimeout(() => refresh().catch(() => {}), 2000);
        throw e;
      }
      await pressed;
      if (over) return;
      if (got.last_seq < Math.max(t.last_seq, seq)) return refresh();  // 화면이 아는 것보다 오래된 응답은 버리고 다시 묻는다
      t = got;
      render();
    });
    return queued;
  }

  let follow = true;  // 사용자가 위로 올려 보는 중이 아니면 항상 마지막 기록을 보여 준다
  const toEnd = () => { if (follow) log.scrollTop = log.scrollHeight; };
  log.addEventListener("scroll", () => { follow = log.scrollHeight - log.scrollTop - log.clientHeight < 40; });
  new ResizeObserver(toEnd).observe(log);
  function add(e) {
    if (e.kind === "step_started") doing[e.step] = "";
    else if (e.kind === "tool_request") doing[e.step] = `${e.data.path ?? "허용되지 않는 경로"} ${TOOL[e.data.tool] ?? e.data.tool}`;
    else if (e.kind === "message") doing[e.step] = clip(e.data.text);
    log.append(el("li", {}, el("span", { className: "n" }, String(e.seq)), el("span", {}, KIND[e.kind] ?? e.kind),
      el("span", {}, e.step && STEP[e.step] ? el("span", { className: "soft" }, `${STEP[e.step]} `) : "", describe(e))));
    toEnd();
  }

  // 마지막으로 받은 seq 다음부터 이어 받는다. 이미 받은 seq는 버리고, 건너뛰면 다시 연결해 채운다.
  let seq = 0, ws = null, retry = 0, timer = null;
  function connect() {
    ws = new WebSocket(`ws://${location.host}/tasks/${id}/events?after_seq=${seq}`);
    ws.onopen = () => { if (retry) refresh().catch(() => {}); retry = 0; setLink("실시간 연결됨"); };
    ws.onmessage = (m) => {
      const e = JSON.parse(m.data);
      if (e.seq <= seq) return;
      if (e.seq !== seq + 1) { ws.close(); return; }
      seq = e.seq;
      add(e);
      refresh().catch(() => {});
    };
    ws.onclose = (c) => {
      if (over) return;
      if (c.code === 1000) { setLink(""); return; }
      const wait = Math.min(10, 2 ** retry++);
      setLink(`연결 끊김, ${wait}초 뒤 다시 연결`, true);
      timer = setTimeout(async () => {
        let got = null;
        try { got = await api(`/tasks/${id}`); } catch (e) { if (e.status === 401) return; }  // 세션 만료면 연결 화면으로
        if (over) return;
        if (got && got.last_seq < seq) return route();  // 서버가 이전 DB로 돌아갔다: 화면의 기록을 버리고 처음부터
        connect();
      }, wait * 1000);
    };
  }
  // 나눠 맡은 일의 소식은 이 작업의 기록에 오지 않는다. 함께 하는 동안만 다시 읽는다
  const parts = setInterval(() => { if (!document.hidden && t.goal?.items && t.state === "running") refresh().catch(() => {}); }, 1500);
  stream = { close() { over = true; clearTimeout(timer); clearInterval(parts); ws?.close(); } };
  render();
  connect();
}

// ── 길 찾기 ──
/** 고양이 사무실(office/)은 열 때만 내려받는다. id가 있으면 그 작업의 기록을 다시 재생한다. */
async function showOffice(id) {
  const mine = turn, office = await import("/office.js").catch(() => { throw new ApiError(0, "offline", "사무실 화면을 읽지 못했습니다. 서버가 켜져 있는지 확인하고 새로 고침하세요"); });
  const past = id && await Promise.all([api(`/tasks/${id}`), api(`/tasks/${id}/events`)]);
  if (mine !== turn) return;
  stream = office.open(app, { el, api, once, toast, redraw, setLink, clip, clock, because, stateTag, askView, views, showMissing, ASK, WORKER, TERMINAL: ["succeeded", "cancelled", "failed"], steady: () => pressed }, past);
}
async function route() {
  const hash = location.hash.slice(1);
  if (hash.startsWith("code=")) {  // 일회용 링크: 주소와 방문 기록에서 바로 지운다
    const q = new URLSearchParams(hash);
    history.replaceState(null, "", q.get("t") ? `#/t/${encodeURIComponent(q.get("t"))}` : "#/");
    try { await api("/web/session", { method: "POST", body: { code: q.get("code") } }); } catch (e) { return showConnect(e.message); }
    return route();
  }
  leave();
  const mine = turn;
  const [, kind, arg] = hash.split("/");
  try {
    if (kind === "p") await showTasks(decodeURIComponent(arg));
    else if (kind === "t") await showTask(arg);
    else if (kind === "office") await showOffice(arg);
    else await showTargets();
  } catch (e) {
    if (mine !== turn) return;  // 이미 떠난 화면의 실패가 지금 화면을 지우지 않게
    if (e.status === 404) showMissing("작업을 찾을 수 없습니다");
    else if (e.status !== 401) showMissing(e.message);
  }
}
addEventListener("hashchange", route);
route();
