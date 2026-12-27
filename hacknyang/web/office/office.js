// 고양이 사무실 화면. 원장의 기록을 받아 장면으로 바꾸고(office-story.js) 그림에 시킨다(office-paint.js).
// 지금(#/office)은 WebSocket /events로 모든 작업을 함께 듣고, 다시 보기(#/office/<작업>)는 그 작업의 기록을 처음부터 재생한다.
// 여기서 결정을 새로 만들지 않는다. 승인 창은 작업 화면의 것(kit.askView)을 그대로 띄운다.
import { CATS, STAGES, createStory, ga } from "/office-story.js";
import { createPaint } from "/office-paint.js";

const OLD = 10_000;  // 이보다 오래된 기록은 움직임 없이 결과만 보여 준다
const MEANS = [
  ["일을 맡김", "아르콘의 지휘봉에서 그 냥이에게 음표가 날아가고, 진행판의 쪽지가 그 칸으로 옮겨 갑니다."], ["승인 요청", "냥이가 내 책상 앞으로 와서 서류를 건넵니다. 승인하면 발도장이 찍혀 돌아가고, 거절하면 도장 없이 돌아갑니다. 걷지 않는 냥이의 서류는 자리에서 날아옵니다."],
  ["지식 구슬", "일을 맡은 냥이가 네오에게 가서 구슬을 받아 자리로 돌아옵니다. 구슬은 쪽지와 같은 색입니다."],
  ["네오의 지식 그물", "네오의 머리 위에 뜬 점과 선입니다. 셋에서 시작해 끝난 단계가 하나 늘 때마다 점이 하나씩, 열다섯까지 켜집니다."],
  ["책상 앞에 섬", "승인을 기다리는 냥이입니다. 답을 받으면 자리로 돌아갑니다. 냥이가 아직 걷는 중이어도 바로 결정할 수 있습니다."],
  ["막힘", "시험이나 검사를 통과하지 못하면 땀을 흘리고, 쪽지에 빨간 느낌표가 붙습니다."], ["구독 한도", "눈을 감고 쉽니다. 다른 구독 워커가 이어받으면 서류가 레스큐에게 넘어갑니다."],
  ["단계가 끝남", "그 냥이가 폴짝 뜁니다. 작업이 모두 끝나면 다 같이 뛰고 쪽지가 초록색이 됩니다."], ["책장에 다녀옴", "산책이고 일이 아닙니다. 열린 작업과 결정할 일이 하나도 없을 때만 나섭니다. 구슬도 말풍선도 없고, 새 일이 들어오면 돌아옵니다. 작업이 하나라도 열려 있으면 걷는 냥이는 모두 일하는 중입니다."],
  ["기록과 관계없음", "숨쉬기, 눈 깜빡임, 꼬리, 네오의 책에서 나는 은은한 빛, 냥이를 가리키면 네오에게서 이어지는 하늘색 빛, 그리고 그림에 처음부터 있던 음표와 말풍선입니다."],
];

/** 장면을 하나씩, 알아볼 수 있는 빠르기로 내보낸다. 엔진은 몇 밀리초 만에 여러 단계를 지나기도 한다. */
function createLine(show, hurry, calm) {
  let line = [], next = 0, timer = 0, on = true, rate = 1, left = 0;
  function step() {
    clearTimeout(timer); timer = 0;
    while (on && line.length) {
      const wait = next - performance.now();
      if (wait > 0) { timer = setTimeout(step, wait); return; }
      const b = line.shift();
      const pace = rate / (hurry && line.length > 24 ? .3 : hurry && line.length > 10 ? .6 : 1);
      next = performance.now() + (b.hold + (calm() ? 0 : b.trip ?? 0)) * 1000 / pace;
      show(b, pace);
    }
  }
  return {
    push(...more) { line.push(...more); step(); }, // 멈추거나 빠르기를 바꿔도 이 장면의 남은 몫은 그대로 둔다. 걷던 냥이가 마저 걷는다
    play(v) { const now = performance.now(); if (on && !v) left = Math.max(0, next - now); if (!on && v) next = now + left; on = v; step(); },
    speed(v) { const now = performance.now(); next = now + Math.max(0, next - now) * rate / v; left *= rate / v; rate = v; step(); },
    /** 남은 장면을 꺼내고 비운다. */
    drain() { const rest = line; line = []; next = left = 0; clearTimeout(timer); return rest; }, get left() { return line.length; },
  };
}

export function open(app, kit, past) {
  const { el, clip, clock } = kit, calm = matchMedia("(prefers-reduced-motion: reduce)");
  const say = { worker: (k) => kit.WORKER[k] ?? k, why: (code) => kit.because(code, ""), clock: (iso) => clock(iso) };
  const live = !past, steps = new Map(), known = new Map();  // 작업별로 지금 보여 준 단계 표, 서버가 알려 준 작업
  let story = createStory(say), over = false, still = calm.matches, held = null, focus = null, picked = false, log = [], asks = [], skew = 0, seen = "", card = "";

  // ── 화면 뼈대 ──
  const canvas = el("canvas", { "aria-hidden": "true" }), tip = el("div", { className: "tip", hidden: true });
  const picture = el("img", { width: 2760, height: 1610, alt: "위에서 비스듬히 본 만화 사무실. 고양이 20마리가 방마다 일하거나 쉬고, 가운데 단상에서 왕관을 쓴 고양이가 지휘합니다. 여섯은 일을 맡으면 별 모자를 쓰고 빛나는 책을 든 네오에게 걸어가 구슬을 받아 오고, 승인을 기다릴 때는 내 책상 앞에 섭니다. 누가 무엇을 하는지는 아래 냥이 목록에 글로도 나옵니다." });
  const stage = el("div", { className: "stage" }, picture, canvas, tip), pan = el("div", { className: "pan" }, stage), ask = el("div", { className: "asking", hidden: true });
  const status = el("p", { role: "status" }), tools = el("div", { className: "tools" }), chips = el("div", { className: "chips" }), job = el("div"), list = el("ol", { className: "stages" }), told = el("ol", { className: "told" }), again = el("div");
  const cats = el("ul", { className: "cats" }), box = el("dialog", { className: "deciding", "aria-label": "승인 요청" });
  const paint = createPaint({ canvas, picture, atlasSrc: "/office-cats.webp", walkSrc: "/office-walk.webp", onPaint: place, onStroll: roster });
  const line = createLine((b, pace) => { paint.pace(pace); paint.act(b.acts, still); after(b); draw(); }, live, () => still);
  canvas.paint = paint;  // 시험이 냥이의 실제 위치를 묻는 곳

  // ── 장면이 바뀔 때 글로 된 곳도 함께 ──
  function after(b) {
    if (b.steps) steps.set(b.task, b.steps);
    if (b.text) { log.push(b); if (log.length > 60) log = log.slice(-40); }
    if (!live) for (const [what, id] of b.acts) { if (what === "ask") asks.push(id); else if (what === "answer") asks = asks.filter((x) => x !== id); }
  }
  /** 움직이지 않고 결과만: 처음 열었을 때, 가려져 있던 동안, 움직임을 멈춰 두었을 때 */
  function settle(beats) { if (!beats.length) return; paint.act(beats.flatMap((b) => b.acts), true); beats.forEach(after); }

  const STAGE_WORD = { on: "진행 중", bad: "통과 못 함", wait: "결정 대기", dim: "결론 없음", off: "멈춤" };
  function draw() {
    if (over) return;
    if (!live) paint.count(asks.length, "승인");
    paint.net(3 + [...steps.values()].flatMap(Object.values).filter((x) => x.st === "done").length);  // 지금 보여 준 단계 표에서 끝난 것만 센다
    const now = steps.get(focus) ?? {};
    list.replaceChildren(...STAGES.map(([key, name]) => { const s = now[key], who = s && (s.who === "me" ? "나" : CATS[s.who]?.name); return el("li", { className: s?.st ?? "" }, el("span", {}, name), el("small", {}, [who, STAGE_WORD[s?.st]].filter(Boolean).join(", "))); }));
    const many = known.size > 1;
    told.replaceChildren(...log.slice(-7).reverse().map((b) => el("li", {}, el("time", {}, clock(new Date(b.ts).toISOString())), el("span", {}, b.text, many && b.task !== focus && known.has(b.task) && !b.text.includes(known.get(b.task).title) ? el("small", {}, ` ${clip(known.get(b.task).title, 24)}`) : ""))));
    paint.free(live && !line.left && !asks.length && [...known.values()].every((t) => kit.TERMINAL.includes(t.state)));  // 열린 작업이 없고 보여 줄 장면도 남지 않았을 때만 산책한다
    roster();
    if (!live) status.textContent = `${line.left ? "지난 기록을 다시 보여 줍니다. 지금 일어나는 일이 아닙니다." : "여기까지가 이 작업의 기록입니다."}`;
    place();
  }
  function roster() {
    for (const b of cats.querySelectorAll("button")) { const text = doing(b.dataset.cat); b.dataset.st = paint.doing(b.dataset.cat).st; if (b.lastChild.textContent !== text) b.lastChild.textContent = text; }
  }
  function doing(id) {
    const { jobs } = paint.doing(id), j = jobs[0];
    if (!j) return paint.strolling(id) ? "책장에 다녀오는 중" : CATS[id].idle;
    const what = j.st === "limit" ? `구독 한도에 걸려 쉬는 중${j.until ? `, ${clock(j.until)}에 풀림` : ""}` : j.doing ?? `${j.label}하는 중`, text = j.item ? `${j.item}: ${what}` : what;  // 나눠 맡은 일이면 무엇을 맡았는지부터
    return jobs.length > 1 ? `${text} (다른 일 ${jobs.length - 1}건)` : text;
  }

  // ── 냥이를 가리키거나 누르면 ──
  function hold(id) {
    if (held === id) return;
    held = id; tip.hidden = !id; paint.hold(id);
    place();
  }
  function place() {
    if (!held) return;
    const [x, y, y2] = paint.where(held), j = paint.doing(held).jobs[0], text = doing(held), more = j ? `${clip(j.title, 40)}${j.worker ? `, ${say.worker(j.worker)}` : ""}` : CATS[held].job;
    if (tip.dataset.text !== held + text + more) { tip.dataset.text = held + text + more; tip.replaceChildren(el("b", {}, CATS[held].name), el("i", {}, CATS[held].code), el("span", {}, text), el("small", {}, more)); }
    const h = tip.offsetHeight, below = y2 + 8 + h <= stage.clientHeight;
    tip.style.transform = `translate(${Math.max(6, Math.min(stage.clientWidth - tip.offsetWidth - 6, x - tip.offsetWidth / 2))}px, ${below ? y2 + 8 : y - h - 8}px)`;
  }
  const point = (e) => { const r = canvas.getBoundingClientRect(); hold(paint.at(e.clientX - r.left, e.clientY - r.top)); };
  canvas.addEventListener("pointermove", (e) => e.pointerType === "mouse" && point(e));
  canvas.addEventListener("pointerdown", point);
  canvas.addEventListener("pointerleave", (e) => e.pointerType === "mouse" && hold(null));
  function find(id) {
    const smooth = calm.matches ? "auto" : "smooth";
    stage.scrollIntoView({ block: "nearest", behavior: smooth });
    pan.scrollTo({ left: paint.where(id)[0] - pan.clientWidth / 2, behavior: smooth });
    hold(null); hold(id);
  }

  // ── 단추 ──
  const button = (text, onclick, props = {}) => el("button", { type: "button", onclick, ...props }, text);
  const toggle = (text, on, work) => button(text, (e) => { const v = e.currentTarget.getAttribute("aria-pressed") !== "true"; e.currentTarget.setAttribute("aria-pressed", String(v)); work(v); }, { "aria-pressed": String(on) });
  const calmly = (v) => { still = v; if (live && v) settle(line.drain()); paint.quiet(v); draw(); };
  tools.append(...(live ? [] : [button("멈춤", (e) => { const go = e.currentTarget.textContent === "재생"; e.currentTarget.textContent = go ? "멈춤" : "재생"; paint.play(go); line.play(go); }, { className: "main" }), toggle("2배속", false, (v) => { paint.pace(v ? 2 : 1); line.speed(v ? 2 : 1); }), button("처음부터", () => replay())]),
    toggle("움직임 줄이기", still, calmly), toggle("이름표", false, (v) => paint.names(v)));

  // ── 결정할 일 ── 지금 화면에서만. 서버가 알려 준 목록이고 기록에서 짐작하지 않는다
  const NEED = {
    tool: (a) => [`${ga(CATS[story.get(a.task_id)?.jobs.get(a.step)?.cat ?? "archon"].name)} 승인을 기다립니다`, `${a.subject} 파일을 써도 될까요?`], final: (a, t) => ["아르콘이 최종 승인을 기다립니다", `'${clip(t?.title, 60)}' 결과를 확정할까요?`],
    split: (a, t) => ["아르콘이 나눈 계획의 승인을 기다립니다", `'${clip(t?.title, 60)}'을 이렇게 나눠도 될까요?`],
    remote_planned: (a, t) => ["액세스가 원격 빌드를 보내도 되는지 묻습니다", clip(t?.title, 60)],
  };
  function drawAsk() {
    const a = [...asks].sort((x, y) => x.since < y.since ? -1 : 1)[0], t = a && known.get(a.task_id), key = JSON.stringify([a, asks.length, t?.title]);
    if (box.open && !asks.some((x) => x.id === box.dataset.id)) { const id = box.dataset.id; setTimeout(() => { if (box.dataset.id === id) box.close(); }, 1200); }  // 다른 곳에서 결정했거나 무효가 된 요청
    if (key === card) return;
    card = key; ask.hidden = !a;
    if (!a) return ask.replaceChildren();
    const [head, body] = NEED[a.kind]?.(a, t) ?? [kit.ASK[a.kind](a)[0], clip(t?.title, 60)], here = ["tool", "split", "final"].includes(a.kind);
    kit.redraw(ask, el("div", {}, el("b", {}, head), el("span", {}, body, asks.length > 1 && el("small", {}, ` 그 밖에 ${asks.length - 1}건`))),
      here ? button("보고 결정하기", () => kit.once(ask, () => decide(a, t)), { className: "decide" }) : el("a", { className: "decide", href: `#/t/${a.task_id}` }, "작업 화면에서 보기"));
  }
  async function decide(a, t) {
    const full = (await kit.api(`/tasks/${a.task_id}/approvals`)).find((x) => x.id === a.id);
    if (full?.step === "split") await kit.views();
    if (over) return;
    if (!full) return kit.toast("이미 처리된 요청입니다");
    box.dataset.id = a.id;
    box.replaceChildren(el("div", { className: "row between" }, el("p", { className: "soft" }, `${t?.target}: `, el("a", { href: `#/t/${a.task_id}` }, clip(t?.title, 80))), button("닫기", () => box.close())), kit.askView(full, () => box.close()));
    box.showModal();
  }

  // ── 옆 칸 ──
  function look(id) { focus = id; picked = true; seen = ""; drawTasks([...known.values()]); draw(); }
  function drawTasks(tasks) {
    const open = tasks.filter((t) => !kit.TERMINAL.includes(t.state)), key = JSON.stringify([tasks, focus]);
    if (!picked || !known.has(focus)) {  // 사람이 고르지 않았으면 결정을 기다리는 작업, 지금 보던 작업, 최근 작업 순
      picked = false;
      focus = (open.find((t) => t.state === "waiting_approval") ?? open.find((t) => t.id === focus) ?? open.find((t) => t.state === "running") ?? open[0] ?? tasks.find((t) => t.id === focus) ?? tasks[0])?.id ?? null;
    }
    if (key === seen) return;
    seen = JSON.stringify([tasks, focus]);
    const t = known.get(focus), own = open.filter((x) => !x.goal_id), going = own.filter((x) => x.state !== "stopped").length;  // 나눠 맡은 일은 목표 하나로 센다
    status.replaceChildren(...(open.length ? [`${going ? `작업 ${going}건이 진행 중입니다.` : `멈춘 작업이 ${own.length}건 있습니다.`} ${asks.length ? `결정할 일이 ${asks.length}건 있습니다.` : "지금 결정할 일은 없습니다."}`]
      : ["지금은 모두 쉬고 있습니다. ", el("a", { href: "#/" }, "프로젝트를 골라 작업을 시작"), "하면 냥이들이 움직입니다."]));
    kit.redraw(chips, open.length > 1 ? open.slice(0, 8).map((x) => button([x.item ? `${x.item}: ` : "", clip(x.title, 22), " ", kit.stateTag(x)], () => look(x.id), { "aria-pressed": String(x.id === focus) })) : "");
    kit.redraw(job, t ? [el("h2", { className: "title" }, clip(t.title, 60)), el("p", {}, kit.stateTag(t), ` ${t.target}, `, el("a", { href: `#/t/${t.id}` }, "작업 화면 열기"))] : el("h2", {}, "아직 작업이 없습니다"));
    const done = tasks.filter((x) => !x.goal_id && kit.TERMINAL.includes(x.state)).slice(0, 3);
    kit.redraw(again, done.length ? [el("h2", {}, "지난 작업 다시 보기"), el("ul", {}, done.map((x) => el("li", {}, el("a", { href: `#/office/${x.id}` }, clip(x.title, 40)), " ", kit.stateTag(x))))] : "");
  }

  // ── 지금: 모든 작업의 소식 ──
  let ws = null, retry = 0, timer = 0;
  async function hear(m) {
    await kit.steady();  // 누르는 중에 단추를 바꿔치우지 않는다
    if (over) return;
    if (m.start) { line.drain(); story = createStory(say); known.clear(); steps.clear(); log = []; seen = card = ""; paint.reset(); }
    const now = Date.parse(m.now), old = [], fresh = [];
    skew = now - Date.now();
    for (const t of m.tasks) { known.set(t.id, t); story.meet(t); }
    for (const e of m.events) { const b = story.tell(e); if (b) (m.start || Date.parse(e.ts) < now - OLD || !paint.moving ? old : fresh).push(b); }  // 처음 열었거나 다시 이었으면 걷지 않고 지금 모습부터
    for (const id of known.keys()) if (!m.tasks.some((t) => t.id === id)) { known.delete(id); steps.delete(id); fresh.push({ task: id, acts: story.forget(id), hold: 0 }); }
    if (old.length || !paint.moving) settle([...line.drain(), ...old]);
    asks = m.asks;
    paint.count(asks.length, asks.every((a) => ["tool", "split", "final", "remote_planned"].includes(a.kind)) ? "승인" : "결정");
    document.title = `${asks.length ? `(${asks.length}) ` : ""}고양이 사무실 - HackNyang MAO`;
    drawTasks(m.tasks); drawAsk(); draw();
    if (paint.moving) line.push(...fresh); else { settle(fresh); draw(); }
  }
  let turn = Promise.resolve();  // 소식은 온 차례대로 하나씩
  function connect() {
    ws = new WebSocket(`ws://${location.host}/events`);
    ws.onopen = () => { retry = 0; kit.setLink("실시간 연결됨"); };
    ws.onmessage = (m) => { turn = turn.then(() => hear(JSON.parse(m.data))).catch((e) => console.error(e)); };
    ws.onclose = () => {
      if (over) return;
      const wait = Math.min(10, 2 ** retry++);
      kit.setLink(`연결 끊김, ${wait}초 뒤 다시 연결`, true);
      timer = setTimeout(async () => {
        try { await kit.api("/board"); } catch (e) { if (e.status === 401) return; }  // 세션 만료면 연결 화면으로
        if (!over) connect();
      }, wait * 1000);
    };
  }
  const hidden = () => { if (document.hidden && live && line.left) { settle(line.drain()); draw(); } };
  const minute = setInterval(() => { if (!live || line.left) return; const up = story.rested(Date.now() + skew); if (up.length) { paint.act(up, still); draw(); } }, 1000);

  // ── 다시 보기: 작업 하나의 기록을 처음부터 ──
  function replay() {
    const [t, events] = past;
    line.drain(); story = createStory(say); log = []; asks = []; steps.clear(); paint.reset();
    story.meet({ id: t.id, title: clip(t.prompt, 60), target: t.target, worker: t.worker, order: t.order, goal_id: t.goal_id, item: t.item });
    const beats = events.map((e) => story.tell(e)).filter(Boolean);
    beats.forEach((b, i) => { b.hold = Math.max(b.hold, Math.min(3.5, ((beats[i + 1]?.ts ?? b.ts) - b.ts) / 1000) - (b.trip ?? 0)); });  // 기다린 시간은 줄여서 보여 준다
    line.push(...beats); draw();
  }

  // ── 시작 ──
  /** 냥이 소개의 얼굴. office-faces.webp 한 장에 냥이 표의 차례대로 가로 다섯씩 들어 있다 */
  function face(i) { const f = el("i", { className: "face", "aria-hidden": "true" }); f.style.backgroundPosition = `${i % 5 * 25}% ${Math.floor(i / 5) * 100 / 3}%`; return f; }
  async function start() {
    let css = document.querySelector('link[href="/office.css"]');
    if (!css) { css = el("link", { rel: "stylesheet", href: "/office.css" }); const ready = new Promise((ok) => { css.onload = css.onerror = ok; }); document.head.append(css); await ready; }
    if (over) return;
    document.body.classList.add("in-office");
    cats.append(...Object.entries(CATS).map(([id, c], i) => el("li", {}, button([face(i), el("strong", {}, c.name), el("small", {}, `${c.code}, ${c.job}`), el("em", {}, c.idle)], () => find(id), { "data-cat": id, className: c.core ? "core" : "" }))));
    if (past) {
      const [t] = past;
      focus = t.id; known.set(t.id, { ...t, title: clip(t.prompt, 60) });
      job.append(el("h2", { className: "title" }, clip(t.prompt, 60)), el("p", {}, kit.stateTag(t), ` ${t.target}, `, el("a", { href: `#/t/${t.id}` }, "작업 화면 열기")));
      again.append(el("p", {}, el("a", { href: "#/office" }, "지금 사무실로 가기")));
      document.title = "사무실 다시 보기 - HackNyang MAO";
    }
    app.replaceChildren(el("div", { className: "office-page" }, el("header", {}, el("h1", {}, live ? "고양이 사무실" : "사무실 다시 보기"), status),
      el("div", { className: "desk" }, el("div", {}, el("div", { className: "office" }, pan, ask), tools), el("section", { className: "side", "aria-label": "진행 상황" }, chips, job, list, el("h2", {}, "기록"), told, again)),
      el("section", { className: "roster" }, el("h2", {}, "누가 누구인지"), el("p", {}, "누르면 위 그림에서 찾아 줍니다."), cats),
      el("details", {}, el("summary", {}, "움직임의 뜻"), el("dl", {}, MEANS.flatMap(([a, b]) => [el("dt", {}, a), el("dd", {}, b)])))), box);
    await Promise.race([document.fonts.load("20px Jua", "가"), new Promise((r) => setTimeout(r, 2500))]).catch(() => {});  // 글꼴이 없어도 사무실은 연다
    paint.quiet(still);
    await paint.start(stage.clientWidth * Math.min(2, devicePixelRatio || 1) > 1900 ? "/office-2760.webp" : "/office-1600.webp");
    if (over) return;
    pan.scrollLeft = paint.where("archon")[0] - pan.clientWidth / 2;
    document.addEventListener("visibilitychange", hidden);
    if (live) connect(); else replay();
  }
  start().catch((e) => { if (!over) kit.showMissing(e.message); });
  return { close() { over = true; clearTimeout(timer); clearInterval(minute); line.drain(); ws?.close(); paint.close(); if (box.open) box.close(); document.removeEventListener("visibilitychange", hidden); document.body.classList.remove("in-office"); } };
}
