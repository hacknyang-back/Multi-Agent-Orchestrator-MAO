// 나눠 맡기기의 화면: 나눈 계획, 일마다의 진행, 새 판 알림. 첫 화면을 가볍게 두려고 필요한 때만 내려받는다(app.js의 views).
export function make({ el, api, once, clip, clock, because }) {
  /** 새 판으로 바꾸며 한 번 알릴 것. 되돌아갈 수 없는 변경이라 사본의 자리를 함께 알린다. */
  function noticeView(n, done) {
    const box = el("section", { className: "sheet stack", "aria-label": "새 판 알림" }, el("h2", {}, "새 판에 맞게 기록의 모양을 바꿨습니다"),
      el("p", {}, "지난 기록과 진행 중이던 작업은 그대로 있습니다. 다만 이제 옛 판으로는 이 자료를 열 수 없습니다. 바꾸기 전의 사본을 남겨 두었습니다."),
      el("p", {}, el("code", {}, n.backup)),
      el("div", {}, el("button", { type: "button", onclick: () => once(box, async () => { await api("/notice/seen", { method: "POST" }); await done(); }) }, "확인했습니다")));
    return box;
  }

  /** 나눈 계획: 일마다 할 일, 바꿀 곳, 끝났다는 기준, 먼저 끝나야 하는 일. */
  const planView = (p) => [
    el("p", {}, `일 ${p.items.length}개로 나눴습니다. 한 번에 ${p.together}개까지 함께 합니다. 메모리나 한도가 모자라면 더 적게 합니다.`),
    p.notes.length ? el("ul", { className: "warn" }, p.notes.map((n) => el("li", {}, n))) : null,
    el("ol", { className: "parts" }, p.items.map((i) => el("li", {}, el("strong", {}, i.id), el("p", {}, i.what), el("dl", {},
      el("dt", {}, "바꿀 곳"), el("dd", {}, i.paths.map((x, n) => [n ? ", " : "", el("code", {}, x)])), el("dt", {}, "끝났다는 기준"), el("dd", {}, i.done),
      el("dt", {}, "먼저 끝날 일"), el("dd", {}, i.after.join(", ") || "없음. 바로 시작합니다"), i.check.length ? [el("dt", {}, "확인할 시험"), el("dd", {}, i.check.join(", "))] : []))))];
  const PART = { done: "good", asking: "wait", failed: "bad", stopped: "wait", lost: "bad", blocked: "wait" };
  /** 나눠 맡은 일마다 지금 어디까지 왔나. */
  function goalView(g) {
    const done = g.items.filter((i) => i.state === "done").length;
    return el("section", { className: "sheet" }, el("h2", {}, `나눠 맡은 일 ${g.items.length}개 가운데 ${done}개 끝남`), g.problem ? el("p", { className: "warn" }, g.problem) : "",
      el("ul", { className: "rules" }, g.items.map((i) => el("li", {}, el("strong", {}, i.task ? el("a", { href: `#/t/${i.task}` }, i.id) : i.id), el("span", { className: `state ${PART[i.state] ?? ""}` }, i.word),
        el("span", { className: "soft" }, `${clip(i.what)}${i.after.length ? `. 먼저 끝날 일: ${i.after.join(", ")}` : ""}`),
        ["failed", "stopped"].includes(i.state) ? el("span", { className: "soft" }, because(i.reason, i.reason ?? "")) : i.resume_at ? el("span", { className: "soft" }, `${clock(i.resume_at)}에 이어갑니다`) : ""))));
  }

  /** 지금 무슨 일이고 무엇을 하면 되나. 나누기와 관계없으면 null. */
  function brief(t, a, free) {
    const parts = t.goal?.items, left = parts?.filter((i) => i.state !== "done").map((i) => i.id) ?? [], ask = t.goal?.asks?.[0];
    if (a?.step === "split" && t.state === "waiting_approval") return ["일을 이렇게 나눠도 될지 결정하세요", "승인하면 서로 기다리지 않아도 되는 일부터 함께 시작합니다."];
    if (ask) return [`나눠 맡은 일 '${ask.item}'의 에이전트가 파일을 쓰려고 허락을 기다립니다`, `${t.goal.asks.length > 1 ? `모두 ${t.goal.asks.length}건입니다. ` : ""}내용을 보고 승인하거나 거절하세요.`];
    if (t.state === "running" && t.step === "work#0" && parts) return [`나눠 맡은 일 ${parts.length}개 가운데 ${parts.length - left.length}개를 끝냈습니다`, free];
    if (t.state === "succeeded" && t.reason === "goal_partial") return ["끝난 일만 확정했습니다. 아직 완료가 아닙니다", parts ? `남은 일 ${left.length}개: ${left.join(", ")}` : "남은 일은 처음 목표의 화면에 있습니다."];
    if (t.goal?.goal && t.state === "succeeded") return ["맡은 일을 끝내 목표에 넘겼습니다", "저장소에는 합친 결과를 승인한 뒤에 들어갑니다."];
    return null;
  }
  /** 나눠 맡은 일들을 진행 단계의 '구현' 한 줄로. */
  function making(t) {
    const parts = t.goal.items, done = parts.filter((i) => i.state === "done").length, what = `나눠 맡은 일 ${parts.length}개 가운데 ${done}개 끝남`;
    if (t.goal.asks?.length) return ["you", "내 차례", `${what}. 쓰기 승인을 기다립니다`];
    if (done === parts.length) return ["pass", "완료", what];
    return t.state === "running" && t.step === "work#0" ? ["run", "진행 중", what] : [t.state === "queued" ? "" : "hand", "남은 일 있음", what];
  }

  return { noticeView, planView, goalView, brief, making };
}
