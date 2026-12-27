// 정해진 그림 위에 얹는 움직임. 그림은 <img>가 보여 주고, 이 캔버스는 움직이는 것만 그린다.
// 냥이는 다시 그리지 않는다. 그림에서 테두리대로 오려(office-parts.js) 아주 조금 늘이고 기울일 뿐이다.
// 말풍선, 음표, 쪽지, 서류, 지식 그물의 점은 모두 원장의 기록에서 나온다(office-story.js). 기록과 관계없는 움직임은 숨쉬기, 눈 깜빡임, 꼬리, 네오의 책에서 나는 은은한 빛,
// 냥이를 가리켰을 때의 빛줄기, 그리고 사무실이 쉴 때(free) 책장에 다녀오는 산책뿐이다. 산책은 구슬도 말풍선도 없고, 일이 하나라도 들어오면 바로 그친다.
// 걷는 냥이 여섯은 자리를 비운 동안에만 office-walk.webp의 그림으로 바꿔 그린다. 갈 곳은 office-story.js의 goal이 정하고, 걷는 동안 아무것도 기다리게 하지 않는다.
// 좌표는 그림 원본(3952×1752)의 점이다. 화면에는 그 가운데 건물 둘레(PARTS.view)만 있다.
import { PARTS } from "/office-parts.js";
import { CATS, goal } from "/office-story.js";
import { DOTS, GIFT, LEAP, PACE, along, amble, close, drawCat, drawGlow, drawNet, drawOrb, errand, floorAt, fork, length, makeGlow, trail } from "/office-walk.js";
import { WALK } from "/office-walk-parts.js";

export const [VX, VY, VW, VH] = PARTS.view;
const FPS = 20, CALM = 10, INK = "#3b2519", TAU = Math.PI * 2, LONG_AGO = -99;
const TIP = [1714, 409], DESK = [[1832, 1066], [1742, 1046]], CHAIR = [1757, 992], BOARD = [1545, 470];  // 지휘봉 끝, 내 책상의 서류 자리 둘, 내 책상의 말풍선, 진행판으로 가는 길목
const BRASS = ["#f0b01c", "#d9921a", "#f6c945"], GOLD = "#f2b01e", SKY = "#59b7ff";  // 금색은 아르콘의 지시, 하늘색은 네오의 지식
const TONE = ["yellow", "blue", "pink", "violet"], ORB = ["#ffb52e", "#5fb2f5", "#ff86b8", "#a98bff"], SLOTS = 6;  // ORB: 지식 구슬의 색. 쪽지의 색과 같은 차례
const HEAD = { scout: [1898, 628], atlas: [1992, 1092], neo: [2406, 753], archon: [1570, 372], snap: [1506, 1012], access: [1264, 665], prism: [2815, 1135], flow: [2896, 924] };  // 말풍선이 설 곳. 그림에 이미 있는 말풍선은 새 말풍선이 덮는다
const TAG = { dock: [2030, 668], archon: [1612, 640], neo: [2407, 1012], access: [1252, 846], prism: [2783, 1306], flow: [2902, 1098] };  // 이름표를 옮길 냥이
const REACH = 1.5, STAY = 2;  // 음표가 냥이에게 닿기까지, 답을 받은 냥이가 돌아온 서류를 받고 책상을 떠나기까지(초)
const RANK = ["wait", "stuck", "work", "limit", "pause", "rest"];  // 한 냥이가 여러 작업에 있을 때 보여 줄 순서
const FILL = { wait: "#ffe9a8", stuck: "#ffd5cf", limit: "#dfe3f6", pause: "#ece7e0" };
const LID = { neo: "#4a3350", sentinel: "#ff7d9c", access: "#7fe6e8", prompt: "#9bf08a", dock: "#9fe0ff", cube: "#b996ff", rescue: "#ffb765", loupe: "#ffe27a", scout: "#7fe0f5", snap: "#7fe6e8", aegis: "#ff8d86" };  // 감은 눈의 색. 뜬 눈에서 잰 색을 밝힌 것(네오는 안경알이 희어 어둡게)
const clamp = (v, a = 0, b = 1) => v < a ? a : v > b ? b : v, ease = (v) => v * v * (3 - 2 * v), mix = (a, b, v) => a + (b - a) * v;
const FONT = "Jua, 'Apple SD Gothic Neo', 'Malgun Gothic', 'Noto Sans CJK KR', sans-serif";
const NOTE = ["M-9,9 a7.5,5.6 -20 1 0 11,-1.5 L2,-12 C8,-10 12,-6 10,1 C9,-3 6,-5 5.4,-5.4 L5.4,8 a7.5,5.6 -20 0 1 -14.4,1 Z",
  "M-13,10 a6.4,4.8 -20 1 0 9.6,-1 L-3.4,-5 L9,-8 L9,4 a6.4,4.8 -20 1 0 3.6,3 L12.6,-15 L-7,-10.5 L-7,5.6 a6.4,4.8 -20 0 0 -6,4.4 Z"].map((d) => new Path2D(d));

function bounds(a) {
  let x0 = 1e9, y0 = 1e9, x1 = 0, y1 = 0;
  for (let j = 0; j < a.length; j += 2) { x0 = Math.min(x0, a[j]); x1 = Math.max(x1, a[j]); y0 = Math.min(y0, a[j + 1]); y1 = Math.max(y1, a[j + 1]); }
  return [x0, y0, x1, y1];
}
function outline(a) {
  const p = new Path2D();
  for (let j = 0; j < a.length; j += 2) p[j ? "lineTo" : "moveTo"](a[j], a[j + 1]);
  p.closePath();
  return p;
}
/** 냥이마다 그림에서의 자리: 몸, 꼬리, 팔의 테두리와 축, 눈, 말풍선 자리. 캣타워에서 자는 냥이는 맡은 제품이 없어 이름도 없다 */
const CAST = [...Object.entries(CATS), ["sleeper", { part: "towerL", nap: true }]].map(([id, c], i) => {
  const q = PARTS.path[c.part], r = bounds(q.body);
  const o = { id, c, i, box: PARTS.box[c.part], body: outline(q.body), r, foot: [(r[0] + r[2]) / 2, r[3] - 3], head: HEAD[id] ?? [(r[0] + r[2]) / 2, r[1] - 2], beat: i * 1.7 % 5,
    eyes: [PARTS.box[`${c.part}.eye0`], PARTS.box[`${c.part}.eye1`]].filter(Boolean) };
  if (q.tail) {
    const t = bounds(q.tail), low = [];
    for (let j = 0; j < q.tail.length; j += 2) if (q.tail[j + 1] > t[3] - (t[3] - t[1]) * .16) low.push([q.tail[j], q.tail[j + 1]]);
    Object.assign(o, { tail: outline(q.tail), tr: t, tp: PARTS.root[c.part] ?? low.reduce((s, p) => [s[0] + p[0] / low.length, s[1] + p[1] / low.length], [0, 0]) });
  }
  if (q.arm) Object.assign(o, { arm: outline(q.arm), ar: bounds(q.arm), ap: [1655, 486] });
  if (`${c.part}.body` in PARTS.sprite) o.sprite = { body: PARTS.sprite[`${c.part}.body`], tail: PARTS.sprite[`${c.part}.tail`] };  // 새로 앉은 냥이는 투명 그림이 따로 있다
  return o;
});
const BY = Object.fromEntries(CAST.map((o) => [o.id, o])), NAMED = CAST.filter((o) => o.c.name);
/** 냥이를 가릴 수 있는 가구 */
const FRONT = WALK.front.map((f) => ({ base: f.base, path: outline(f.path), r: bounds(f.path) }));
const tall = (id) => WALK.cats[id].front[0][3] / WALK.scale;

/** picture: 바탕 그림 <img>. 같은 그림을 두 번 펼쳐 두지 않으려고 그 요소에서 바로 오린다. */
export function createPaint({ canvas, picture, atlasSrc, walkSrc, onPaint, onStroll }) {
  const g = canvas.getContext("2d"), box = PARTS.box;
  let img = null, atlas = null, steps = null, glow = null, k = 1, dpr = 1, clock = 0, on = true, still = false, names = false, held = null, raf = 0, last = 0, frames = 0, trips = 0, seen = true, over = false;
  let pace = 1, shine = 0, born = [], idle = false, nextOut = 0;  // 장면의 빠르기(밀리면 빨라진다), 책에서 나는 빛의 세기, 지식 그물의 점이 켜진 때, 사무실이 쉬고 있는가, 다음 산책을 나설 때
  let s = fresh();

  function fresh() {
    return { cat: Object.fromEntries(CAST.map((o) => [o.id, { jobs: new Map(), st: "rest", label: "", at: LONG_AGO, flash: null }])), note: new Map(), stream: [], paper: [], ask: new Map(), hop: {}, party: LONG_AGO, count: 0, word: "승인", counted: LONG_AGO, burst: [],
      walk: Object.fromEntries(CAST.filter((o) => o.c.walks).map((o) => [o.id, { id: o.id, way: trail(o.id, "neo"), s: 0, at: "home", to: "home", want: "home", since: LONG_AGO, turn: 0, v: PACE, far: 0, back: false, side: 1, job: null, orb: null, sat: LONG_AGO, free: 0, stay: 0, until: 0 }])) };
  }

  // ── 걷기 ── 자리는 '제자리에서 시작하는 길(way) 위의 거리(s)' 하나로만 나타낸다. 어디서 마음이 바뀌어도 길을 따라 돌아서고, 건너뛰지 않는다
  // at: 서 있는 곳(걷는 중이면 null), to: 가는 곳, want: 가고 싶은 곳, job: 구슬을 받을 일, orb: 들고 있는 구슬의 색, free: 산책(0 아님, 1 돌아오는 중, 2 책장에 가거나 서 있는 중)
  /** 먼저 온 냥이가 없는 자리 */
  function spot(w, to) {
    const used = Object.values(s.walk).filter((x) => x !== w && x.to === to).map((x) => x.turn), n = WALK.spot[to]?.length ?? 1;
    return Math.max(0, [...Array(n).keys()].find((i) => !used.includes(i)) ?? n - 1);
  }
  function want(w) {
    const c = s.cat[w.id];
    if (w.job && !["work", "wait"].includes(c.jobs.get(w.job.key)?.st)) w.job = null;  // 받기 전에 그 일이 끝났다
    return goal(c.st, Boolean(w.job), w.free === 2);
  }
  function stride(w, dt) {
    const to = want(w);
    if (to === "neo" || to === "moon") w.free = 0;
    if (to !== w.want) Object.assign(w, { want: to, since: clock });
    if (to !== w.to && clock >= Math.max(to === "neo" ? w.job.due : 0, w.at === "moon" ? w.since + STAY / pace : 0)) {
      const turn = spot(w, to);
      Object.assign(w, { to, turn, at: null, v: { neo: errand(w.id).v, moon: PACE, shelf: amble(w.id) }[to] ?? w.v, aim: to === "home" ? null : trail(w.id, to, turn) });
    }
    if (w.at === "neo" && clock >= w.until) { w.orb = w.job.tone; w.job = null; }
    if (w.at === "shelf" && clock >= w.until) w.free = 1;
    if (w.at) return hand(w, clock);
    let go = w.v * pace * dt;
    w.far += go;
    if (w.aim && w.aim !== w.way) {  // 다른 길로: 갈라지는 곳까지만 되돌아간다
      const f = fork(w.way, w.aim), d = Math.min(go, Math.max(0, w.s - f));
      w.s -= d; go -= d; w.back = d > 0;
      if (w.s <= f + .01) w.way = w.aim;
    }
    if (go > 0) {
      const end = w.aim ? length(w.way) : 0;
      if (Math.abs(end - w.s) > .01) w.back = end < w.s;
      w.s = end < w.s ? Math.max(end, w.s - go) : Math.min(end, w.s + go);
      if (w.s === end) arrive(w);
    }
    w.side += ((facing(w).left ? -1 : 1) - w.side) * Math.min(1, dt * 9);
  }
  function arrive(w) {
    w.at = w.to;
    if (w.at === "neo") Object.assign(w, { got: clock, until: clock + GIFT / pace });
    if (w.at === "shelf") w.until = clock + w.stay;
    if (w.at === "home") { if (w.free) { w.free = 0; onStroll?.(); } if (w.orb !== null) s.burst.push({ at: clock, x: BY[w.id].foot[0], y: BY[w.id].r[1] + 60 }); w.orb = null; w.sat = clock; }
  }
  /** 책상에 닿으면 들고 온 서류를 건넨다 */
  function hand(w, t) { if (w.at === "moon") for (const p of s.paper) if (p.who === w.id && p.at === Infinity) Object.assign(p, { a: head(BY[w.id]), at: t }); }
  /** 걷지 않고 있을 곳에 바로 둔다 */
  function snap(w) {
    w.job = w.orb = null; w.free = 0;
    const to = want(w), turn = w.to === to ? w.turn : spot(w, to), way = trail(w.id, to === "home" ? "neo" : to, turn);
    Object.assign(w, { to, want: to, at: to, turn, way, aim: null, s: to === "home" ? 0 : length(way), since: LONG_AGO, sat: LONG_AGO, side: 1 });
    hand(w, LONG_AGO);
  }
  const rest = () => Object.values(s.walk).forEach(snap);
  // ── 산책 ── 일도 결정할 것도 없을 때만. 걷다가 다른 냥이와 겹치지 않을 때를 골라 나선다
  const out = () => Object.values(s.walk).filter((w) => w.at !== "home");
  /** 산책하는 냥이의 t초 뒤 자리. 제자리에 앉아 있으면 null */
  function ahead(w, t) {
    const far = length(w.way), there = w.at ? 0 : (far - w.s) / w.v, off = w.at ? w.until - clock : there + w.stay;
    const d = w.to === "home" ? w.s - w.v * t : t < there ? w.s + w.v * t : far - w.v * Math.max(0, t - off);
    return d > 0 ? along(w.way, d) : null;
  }
  function stroll() {
    if (!idle || clock < nextOut) return;
    const gone = out(), taken = gone.filter((x) => x.to === "shelf").map((x) => x.turn), turn = [0, 1].find((i) => !taken.includes(i));
    nextOut = clock + 1;
    if (gone.length > 2 || turn === undefined) return;
    const w = Object.values(s.walk).filter((x) => x.at === "home").sort((a, b) => a.sat - b.sat)[Math.floor(Math.random() * 2)];  // 오래 앉아 있던 둘 가운데 하나
    if (clock - w.sat < 10) return;
    const go = { ...w, at: null, to: "shelf", way: trail(w.id, "shelf", turn), s: 0, v: amble(w.id), stay: 3 + Math.random() * 4 };
    for (const x of gone) for (let t = 0; t < 30; t += .1) { const p = ahead(go, t), q = ahead(x, t); if (p && q && close(p, q) < 1) return; if (!q) break; }
    Object.assign(w, { free: 2, turn, stay: go.stay }); nextOut = clock + (++trips % 3 ? 3 + Math.random() * 3 : 60 + Math.random() * 30); onStroll?.();  // 셋이 다녀오면 한동안 다 같이 앉아 쉰다
  }
  /** 서 있을 때는 네오나 내 책상 쪽을 보고, 책장 앞에서는 책을 본다 */
  function facing(w) {
    const p = along(w.way, w.s);
    if (w.at) return { ...p, left: false, up: w.at === "shelf" };
    return w.back ? { ...p, left: !p.left, up: !p.up } : p;
  }
  /** 자리를 비운 냥이면 그 냥이의 걸음, 앉아 있으면 null */
  const away = (o) => { const w = s.walk[o.id]; return w && w.at !== "home" ? w : null; };
  function pose(w) {
    const p = facing(w), leap = w.id === "aegis" && p.leg === 1 ? Math.sin(Math.PI * Math.min(1, w.s / Math.hypot(w.way[1][0] - w.way[0][0], w.way[1][1] - w.way[0][1]))) * LEAP : 0;
    return { ...p, id: w.id, far: w.at ? 26 : w.far, lift: leap + (still ? 0 : hop(clock - (s.hop[w.id] ?? LONG_AGO)) * 34) };
  }
  // 지금 그 냥이의 테두리와 말풍선 자리: 걷는 냥이를 따라간다
  const rect = (o) => { const w = away(o); if (!w) return o.r; const p = pose(w), h = tall(o.id); return [p.x - 60, p.y - h - p.lift, p.x + 60, p.y + 3 - p.lift]; };
  const head = (o) => { if (!away(o)) return o.head; const [x0, y0, x1] = rect(o); return [(x0 + x1) / 2, y0]; };

  // ── 장면(acts)을 지금 모습으로 ── 조용히(quiet) 하면 결과만 남기고 움직이지 않는다
  let at = 0;
  const top = (c) => [...c.jobs.values()].reverse().sort((a, b) => RANK.indexOf(a.st) - RANK.indexOf(b.st))[0];
  const DO = {
    job(id, key, job, hop) {
      const c = s.cat[id];
      if (job) { c.jobs.delete(key); c.jobs.set(key, job); } else c.jobs.delete(key);
      const now = top(c), st = now?.st ?? "rest", label = now?.label ?? "";
      if (st !== c.st || label !== c.label) Object.assign(c, { st, label, at });
      if (hop) s.hop[id] = at;
    },
    flash(id, label, secs) { s.cat[id].flash = { label, at, end: at + secs }; },
    stream(id, key, tone) {
      s.stream.push({ id, at, v: pace });
      if (s.walk[id]) s.walk[id].job = { key, tone, due: at + REACH / pace };
    },
    paper(from, to) { s.paper.push({ a: head(BY[from]), b: to ? BY[to].head : BOARD, at: at + (to ? 0 : 1.2), d: 1.8, end: true }); },
    ask(id, who) { const p = { who, a: head(BY[who]), b: DESK[s.ask.size & 1], at: s.walk[who] ? Infinity : at, d: 1.3 }; s.ask.set(id, p); s.paper.push(p); },  // 걷는 냥이는 책상에 닿은 뒤에 건넨다
    answer(id, ok) { const p = s.ask.get(id); if (p) { p.back = p.at === Infinity ? LONG_AGO : at; p.ok = ok; s.ask.delete(id); } },  // 건네기 전이면 돌아올 서류도 없다
    note(key, n) {
      const o = s.note.get(key);
      if (!n) { s.note.delete(key); return seat(); }
      if (!o) { s.note.set(key, { ...n, from: n.col, at, slot: -1 }); return seat(); }
      if (o.col !== n.col) Object.assign(o, { from: o.col, at });
      Object.assign(o, n);
    },
    party() { s.party = at; for (const o of CAST) if (!o.c.nap) s.hop[o.id] = at + (o.r[0] - VX) / VW * 1.4; },
  };
  /** 진행판의 자리는 여섯. 모자라면 끝난 작업의 쪽지부터 떼고, 그래도 없으면 자리가 날 때까지 붙이지 않는다. */
  function seat() {
    const ended = (n) => ["done", "off"].includes(n.mark);
    for (const [, n] of s.note) {
      if (n.slot >= 0) continue;
      const used = new Set([...s.note.values()].map((x) => x.slot));
      n.slot = [...Array(SLOTS).keys()].find((i) => !used.has(i)) ?? -1;
      if (n.slot >= 0 || ended(n)) continue;
      const old = [...s.note].find(([, x]) => ended(x) && x.slot >= 0);
      if (old) { n.slot = old[1].slot; s.note.delete(old[0]); }
    }
  }

  // ── 오려 내기 ── 화면 크기에 맞춰 한 번만 만들어 두고 계속 쓴다
  const cuts = new Map();
  function cut(r, pad) {
    const z = Math.min(1.15, k * 1.35), x = Math.floor(r[0] - pad), y = Math.floor(r[1] - pad), c = document.createElement("canvas");
    c.width = Math.ceil((Math.ceil(r[2] + pad) - x) * z); c.height = Math.ceil((Math.ceil(r[3] + pad) - y) * z);
    const q = c.getContext("2d");
    q.imageSmoothingQuality = "high"; q.scale(z, z); q.translate(-x, -y);
    return [{ c, x, y, w: c.width / z, h: c.height / z }, q];
  }
  const copy = (q, [x, y, w, h]) => { const f = img.naturalWidth / VW; q.drawImage(img, (x - VX) * f, (y - VY) * f, w * f, h * f, x, y, w, h); };
  const piece = (q, [x, y, w, h, ax, ay]) => q.drawImage(atlas, ax, ay, w, h, x, y, w, h);
  const square = (b) => [b[0], b[1], b[0] + b[2], b[1] + b[3]];
  function build() {
    for (const o of CAST) {
      const b = o.box, [plate, p] = cut(square(b), 0), made = { plate };  // 뒤에 메운 바탕: 냥이 테두리 안쪽만
      for (const a of [o.body, o.tail, o.arm]) if (a) { p.fill(a); p.lineWidth = 3.4; p.lineJoin = "round"; p.stroke(a); }
      p.globalCompositeOperation = "source-in"; piece(p, b);
      for (const [name, r] of [["body", o.r], ["tail", o.tr], ["arm", o.ar]]) if (o[name]) {
        const from = o.sprite?.[name], [one, q] = cut(from ? square(from) : r, 3);
        if (from) piece(q, from); else { q.save(); q.clip(o[name]); copy(q, b); q.restore(); }
        made[name] = one;
      }
      made.eyes = o.eyes.map((e) => { const [one, q] = cut(square(e), 0); copy(q, e); return one; });
      cuts.set(o.id, made);
    }
    for (const f of FRONT) {  // 걷는 냥이 앞에 다시 덮을 가구. 빈자리를 얹은 뒤에 오려야 앉아 있던 냥이가 되살아나지 않는다
      const [one, q] = cut(f.r, 2), r = [one.x, one.y, one.w, one.h];
      q.clip(f.path); copy(q, r);
      for (const e of Object.values(WALK.seat)) if (e[0] < r[0] + r[2] && e[0] + e[2] > r[0] && e[1] < r[1] + r[3] && e[1] + e[3] > r[1]) empty(q, e);
      for (const o of CAST) if (o.sprite && o.box[0] < f.r[2] && o.box[0] + o.box[2] > f.r[0] && o.box[1] < f.r[3] && o.box[1] + o.box[3] > f.r[1]) put(cuts.get(o.id).plate, q);  // 가구에 겹쳐 찍힌 새 냥이를 지운다
      f.cut = one;
    }
    for (const [id, e] of Object.entries(WALK.seat)) { const [one, q] = cut(square(e), 0); empty(q, e); seats.set(id, one); }
    if (!glow) glow = makeGlow();
    orbs.length = 0;
    for (const hue of ORB) { const [one, q] = cut([-34, -34, 34, 34], 0); drawOrb(q, 0, 0, 0, hue); orbs.push(one); }
  }
  const orbs = [], seats = new Map(), empty = (q, [x, y, w, h, ax, ay]) => q.drawImage(steps, ax, ay, w, h, x, y, w, h);
  /** 화면 크기에 거의 맞춰 오려 둔 조각이라 가벼운 보간으로 충분하다. 큰 그림에서 바로 줄여 그릴 때만 medium을 쓴다 */
  const put = (one, q = g) => { q.imageSmoothingQuality = "low"; q.drawImage(one.c, one.x, one.y, one.w, one.h); q.imageSmoothingQuality = "medium"; };

  // ── 냥이 ──
  const hop = (dt) => dt > 0 && dt < 1.1 ? Math.abs(Math.sin(dt / 1.1 * TAU)) * (1 - dt / 1.1) : 0;
  function cat(o) {
    const now = s.cat[o.id], made = cuts.get(o.id), c = clock + o.beat, sleepy = o.c.nap || now.st === "limit";
    let up = 1 + (sleepy ? .017 : .011) * (.5 - .5 * Math.cos(c / (sleepy ? 4.6 : 3.4) * TAU)), lean = 0, wag = Math.sin(c * 1.5) * 3.5;
    if (now.st === "work") { up += (c % 2.6 < 1.9 ? Math.abs(Math.sin(c * 7.5)) : 0) * .012; wag = Math.sin(c * 3.2) * 6; }
    if (now.st === "wait") { lean = Math.sin(c * 1.8) * 1.3; wag = Math.sin(c * 2.2) * 5; }
    if (now.st === "stuck") { lean = c % 1.8 < .8 ? Math.sin(c * 26) * 1.3 : 0; wag = Math.sin(c * 9) * 5; }
    if (o.id === "access" && now.st !== "limit") wag = Math.sin(c * 5) * 7;
    if (o.id === "atlas") lean += Math.sin(c * 2.4) * .8;
    if (s.hop[o.id] !== undefined) up += hop(clock - s.hop[o.id]) * .075;
    if (still) { up = 1; lean = 0; wag = 0; }
    if (o.id === "neo") drawGlow(g, glow, clock, .4 + .6 * shine);
    if (made.tail) { g.save(); g.translate(...o.tp); g.rotate(wag * Math.PI / 180); g.translate(-o.tp[0], -o.tp[1]); put(made.tail); g.restore(); }
    g.save(); g.translate(...o.foot); g.rotate(lean * Math.PI / 180); g.scale(1 - (up - 1) * .35, up); g.translate(-o.foot[0], -o.foot[1]);
    if (held === o) { g.strokeStyle = o.id === "neo" ? "#bfe6ff" : "#ffc93c"; g.lineWidth = 13; g.lineJoin = "round"; g.stroke(o.body); }
    put(made.body);
    if (o.eyes.length && (!still || now.st === "limit")) blink(o, made, now, c);
    if (made.arm) {
      const lead = s.stream.some((x) => clock - x.at < 3) ? 11 : 4.5;
      g.translate(...o.ap); g.rotate((still ? 0 : Math.sin(clock * (lead > 5 ? 5.2 : 2.1)) * lead - lead * .35) * Math.PI / 180); g.translate(-o.ap[0], -o.ap[1]); put(made.arm);
    }
    g.restore();
    sweat(o, now);
  }
  function sweat(o, now) {
    const r = rect(o);
    if (now.st === "stuck") for (const d of [0, .5]) {  // 땀방울
      const u = still ? .4 + d * .3 : (clock * .9 + d) % 1, x = r[2] - 14 + u * 16, y = r[1] + 22 - Math.sin(u * 3) * 14 + d * 20;
      g.globalAlpha = 1 - u * u; g.beginPath(); g.moveTo(x, y - 11); g.quadraticCurveTo(x + 9, y + 3, x, y + 7); g.quadraticCurveTo(x - 9, y + 3, x, y - 11);
      g.fillStyle = "#7fd0f5"; g.fill(); g.lineWidth = 3; g.strokeStyle = INK; g.stroke(); g.globalAlpha = 1;
    }
  }
  /** 자리를 비운 냥이. 그린 직후, 바닥선이 발보다 아래에 있는 가구를 그 둘레에만 다시 덮는다 */
  function walker(o, w) {
    const p = pose(w), now = s.cat[o.id], sway = w.at && !still ? Math.sin((clock + o.beat) * 1.8) * 1.3 * Math.PI / 180 : 0;
    g.save(); g.translate(p.x, p.y); g.rotate(sway); g.translate(-p.x, -p.y);
    drawCat(g, steps, { ...p, ring: held === o ? 6.5 * k : 0 });
    g.restore();
    const box = [p.x - 95, p.y - 185 - p.lift, p.x + 95, p.y + 20];
    g.save(); g.beginPath(); g.rect(box[0], box[1], box[2] - box[0], box[3] - box[1]); g.clip();
    for (const f of FRONT) if (f.r[0] < box[2] && f.r[2] > box[0] && f.r[1] < box[3] && f.r[3] > box[1] && p.y < floorAt(f.base, p.x)) put(f.cut);
    g.restore();
    sweat(o, now);
  }
  /** 지식 구슬: 네오의 책에서 나와 냥이의 머리 옆에 들려 자리까지 간다. 앉으면 별이 되어 퍼진다 */
  function gifts() {
    for (const w of Object.values(s.walk)) {
      const giving = w.at === "neo" && w.job;
      if (w.at === "home" || !giving && w.orb === null) continue;
      const p = pose(w), u = giving ? ease(clamp((clock - w.got) / (w.until - w.got))) : 1, [bx, by] = WALK.neo.book, one = orbs[giving ? w.job.tone : w.orb], z = mix(.35, 1, u);
      const x = mix(bx, p.x + w.side * 70, u), y = mix(by, p.y - 122 - p.lift + Math.sin(clock * 3) * 4, u) - Math.sin(u * Math.PI) * 30;
      g.drawImage(one.c, x - one.w / 2 * z, y - one.h / 2 * z, one.w * z, one.h * z);
    }
    if (!still) for (const b of s.burst) { const u = (clock - b.at) / .8; for (let i = 0; i < 6; i++) { const a = i * TAU / 6 + .4; star(b.x + Math.cos(a) * (24 + u * 70), b.y + Math.sin(a) * (20 + u * 56), 12, clamp(1 - u), false); } }
  }
  /** 눈 깜빡임. 한도에 걸린 냥이는 감고 있는다. */
  function blink(o, made, now, c) {
    const q = (c + o.i * .9) % 4.3, asleep = now.st === "limit", shut = asleep ? .02 : q < .2 ? Math.max(.08, Math.abs(q - .1) / .1) : 1;
    if (shut >= 1) return;
    o.eyes.forEach((e, j) => {
      const m = e[1] + e[3] * .54;
      g.drawImage(atlas, e[4], e[5], e[2], e[3], e[0], e[1], e[2], e[3]);
      if (!asleep) { g.drawImage(made.eyes[j].c, e[0], m - e[3] * .54 * shut, e[2], e[3] * shut); return; }
      const tall = Math.max(...o.eyes.map((x) => x[3]));
      g.beginPath(); g.arc(e[0] + e[2] / 2, e[1] + e[3] - tall * .6, Math.min(8, e[2] * .45), .5, Math.PI - .5); g.lineWidth = 3.6; g.lineCap = "round"; g.strokeStyle = LID[o.id] ?? "#fff"; g.stroke();
    });
  }

  // ── 음표 빛줄기 ── 일을 맡은 냥이에게만 간다
  function way([hx, hy]) {
    const x = hx, y = hy + 12, dx = x - TIP[0], dy = y - TIP[1], far = Math.hypot(dx, dy);
    const a = dx > 0 ? [TIP[0] + dx * .22 + 40, TIP[1] - 60 + dy * .1] : dy < 60 ? [1650, 190] : [1910, 640], b = dx > 0 ? [x - dx * .12, y - 90 - far * .16] : dy < 60 ? [1360, 170] : [x + 150, y - 190];
    return (u) => { const v = 1 - u, q = v * v * v, r = 3 * v * v * u, t = 3 * v * u * u, w = u * u * u; return [q * TIP[0] + r * a[0] + t * b[0] + w * x, q * TIP[1] + r * a[1] + t * b[1] + w * y]; };
  }
  function tune(x, y, i, z, a = 1, r = 0) {
    g.save(); g.translate(x, y); g.rotate(r); g.scale(z, z); g.globalAlpha = a; g.lineJoin = "round"; g.strokeStyle = "#fffdf2"; g.lineWidth = 7;
    g.stroke(NOTE[i % 2]); g.fillStyle = BRASS[i % 3]; g.fill(NOTE[i % 2]); g.restore();
  }
  function star(x, y, r, a, gold = true) {
    g.globalAlpha = a; g.beginPath();
    for (let i = 0; i < 8; i++) { const q = i & 1 ? r * .3 : r, z = i * Math.PI / 4; g.lineTo(x + Math.sin(z) * q, y - Math.cos(z) * q); }
    g.closePath(); g.fillStyle = gold ? "#fff6b8" : "#eaf7ff"; g.fill(); g.lineWidth = 2; g.strokeStyle = gold ? "#f0b83a" : SKY; g.stroke(); g.globalAlpha = 1;
  }
  function streams() {
    if (still) return;
    for (const one of s.stream) {
      const dt = (clock - one.at) * one.v;
      if (dt < REACH || !one.end) one.end = head(BY[one.id]);  // 닿을 때까지는 냥이를 따라가고, 닿은 뒤에 냥이가 떠나면 그 자리에서 사라진다
      const pos = way(one.end), front = ease(clamp(dt / REACH)), tail = ease(clamp((dt - 2.4) / 1.5)), N = 44;
      if (tail >= 1) continue;
      g.lineCap = "round";
      for (const [w, col] of [[10, "rgba(255,250,220,.5)"], [3.4, GOLD]]) {
        g.lineWidth = w; g.strokeStyle = col; g.beginPath();
        for (let l = -1.5; l <= 1.5; l++) for (let i = 0; i <= N; i++) {
          const u = mix(tail, front, i / N), [x, y] = pos(u), [x2, y2] = pos(Math.min(1, u + .01)), d = Math.hypot(x2 - x, y2 - y) || 1, pinch = Math.sin(Math.PI * clamp(u * 1.04 + .02)), f = l * 11 * pinch + Math.sin(u * 9 - clock * 4) * 9 * pinch;
          g[i ? "lineTo" : "moveTo"](x - (y2 - y) / d * f, y + (x2 - x) / d * f);
        }
        g.stroke();
      }
      for (let i = 0; i < 6; i++) { const u = dt / 2.6 - i * .13; if (u <= tail || u >= front) continue; const [x, y] = pos(u); tune(x, y + Math.sin(clock * 5 + i) * 9, i, 1.35, clamp(Math.min(u, 1 - u) * 9), Math.sin(clock * 3 + i) * .16); }
      if (front >= 1) { const [x, y] = one.end; for (let i = 0; i < 5; i++) { const z = i * TAU / 5 + clock, r = 46 + (dt - 1.5) * 26; if (r < 100) star(x + Math.cos(z) * r, y + 60 + Math.sin(z) * r * .8, 13, clamp((100 - r) / 40)); } }
    }
    for (const o of CAST) {  // 자리에 앉아 일하는 동안에는 음표가 하나씩 이어진다
      const now = s.cat[o.id], t = clock - Math.max(now.at, s.walk[o.id]?.sat ?? LONG_AGO);
      if (now.st !== "work" || o.id === "archon" || t < 4 || away(o)) continue;
      const dt = (t - 4) % 5, u = dt / 2.6;
      if (u <= 1) { const [x, y] = way(o.head)(u); tune(x, y + Math.sin(dt * 5) * 8, o.i + Math.floor(t / 5) % 10, 1.1, clamp(Math.min(u, 1 - u) * 7), Math.sin(dt * 4) * .2); }
    }
  }

  // ── 진행판, 서류, 말풍선 ──
  const cell = (col, slot) => { const x = [1720, 1782.5, 1846, 1910.5][col] + (slot & 1 ? 28.5 : 2); return [x, 290.3 + (x - 1722) * .5494 + 4 + (slot >> 1) * 25.5]; };
  function board() {
    for (const n of [...s.note.values()].filter((x) => x.slot >= 0).sort((a, b) => a.at - b.at)) {
      const t = clock - n.at, u = still ? 1 : ease(clamp(t / .9)), a = cell(n.from, n.slot), b = cell(n.col, n.slot), x = mix(a[0], b[0], u), y = mix(a[1], b[1], u) - Math.sin(u * Math.PI) * 26 * (n.from !== n.col);
      const p = box[n.mark === "done" ? "green" : TONE[n.tone]], z = .82 * (t < .5 && n.from === n.col && !still ? 1 + (1 - t / .5) * .6 : 1);
      g.globalAlpha = n.mark === "off" ? .45 : 1; g.drawImage(atlas, p[4], p[5], p[2], p[3], x, y, p[2] * z, p[3] * z); g.globalAlpha = 1;
      if (n.mark !== "stuck" && n.mark !== "wait") continue;
      g.beginPath(); g.arc(x + 23, y + 8, 7.5, 0, TAU); g.fillStyle = n.mark === "stuck" ? "#e5484d" : "#ffb21f"; g.fill(); g.lineWidth = 2; g.strokeStyle = INK; g.stroke();
      g.fillStyle = "#fff"; g.fillRect(x + 21.8, y + 3.6, 2.6, 5.4); g.fillRect(x + 21.8, y + 10.2, 2.6, 2.4);
    }
  }
  function sheet(x, y, z, ok, r = 0) {
    g.save(); g.translate(x, y); g.rotate(r); g.scale(z, z); g.beginPath(); g.moveTo(-24, 2); g.lineTo(2, -13); g.lineTo(26, 0); g.lineTo(0, 15); g.closePath();
    g.fillStyle = "#fff"; g.fill(); g.lineWidth = 3.6; g.lineJoin = "round"; g.strokeStyle = INK; g.stroke(); g.lineWidth = 2; g.strokeStyle = "#a79a92"; g.beginPath();
    for (const i of [-1, 0, 1]) { g.moveTo(-9 + i * 6, 4 + i * 3.4 - 2); g.lineTo(4 + i * 6, -4 + i * 3.4 - 2); }
    g.stroke();
    if (ok > 0) {  // 승인의 발도장
      const f = 1 + (1 - ok) * 1.6;
      g.globalAlpha = ok; g.fillStyle = "#e4574f";
      for (const [a, b, c] of [[2, 3, 5.6], [-6, -3, 2.7], [-1, -7, 2.7], [6, -6, 2.7], [10, -1, 2.7]]) { g.beginPath(); g.ellipse(a * f, b * f * .8, c * f, c * f * .8, 0, 0, TAU); g.fill(); }
    }
    g.restore();
  }
  const arc = (a, b, u) => [mix(a[0], b[0], u), mix(a[1], b[1], u) - Math.sin(u * Math.PI) * (60 + Math.hypot(b[0] - a[0], b[1] - a[1]) * .16)];
  function papers() {
    for (const p of s.paper) {
      const u = still ? 1 : clamp((clock - p.at) / p.d);
      if (clock < p.at || (p.end && u >= 1)) continue;
      if (p.back === undefined) { const [x, y] = arc(p.a, p.b, ease(u)); sheet(x, y, 1.15, 0, Math.sin(u * Math.PI) * .3); continue; }
      const v = clamp((clock - p.back - .8) / 1.2);
      if (v < 1 && !still) { const [x, y] = arc(p.b, head(BY[p.who]), ease(v)); sheet(x, y, 1.15, p.ok ? clamp((clock - p.back) / .22) : 0, Math.sin(v * Math.PI) * .3); }
    }
  }
  function bubble(x, y, text, o = {}) {
    const fs = Math.max(27, 14 * dpr / k);
    g.font = `${fs}px ${FONT}`;
    const w = g.measureText(text).width + fs * 1.25 + (o.dot ? fs * .7 : 0), h = fs * 1.72, tip = fs * .5, r = h / 2;
    x = clamp(x, VX + w / 2 + 8, VX + VW - w / 2 - 8);
    const x0 = x - w / 2, y0 = y - tip - h, pop = still ? 1 : 1 + .16 * Math.sin(clamp(o.pop / .35) * Math.PI);
    g.save(); g.translate(x, y); g.scale(pop, pop); g.translate(-x, -y); g.beginPath(); g.moveTo(x0 + r, y0); g.arcTo(x0 + w, y0, x0 + w, y0 + h, r); g.arcTo(x0 + w, y0 + h, x0, y0 + h, r);
    g.lineTo(x + tip * .8, y0 + h); g.lineTo(x, y); g.lineTo(x - tip * .5, y0 + h); g.arcTo(x0, y0 + h, x0, y0, r); g.arcTo(x0, y0, x0 + w, y0, r); g.closePath();
    g.fillStyle = o.fill ?? "#fff"; g.fill(); g.lineWidth = Math.max(4, 1.8 * dpr / k); g.lineJoin = "round"; g.strokeStyle = INK; g.stroke();
    let tx = x0 + fs * .62;
    if (o.dot) { g.fillStyle = "#35b06a"; g.beginPath(); g.arc(tx + fs * .2, y0 + h / 2, fs * .23 * (still ? 1 : 1 + .25 * Math.sin(clock * 6)), 0, TAU); g.fill(); tx += fs * .7; }
    g.fillStyle = INK; g.textBaseline = "middle"; g.textAlign = "left"; g.fillText(text, tx, y0 + h / 2 + fs * .05); g.restore();
  }
  function talk() {
    for (const o of CAST) {
      const now = s.cat[o.id], pop = clock - now.at, [x, y] = head(o);
      if (now.st === "rest") { if (now.flash && !still && clock < now.flash.end) bubble(x, y, now.flash.label, { dot: true, pop: clock - now.flash.at }); continue; }
      const coming = now.st === "work" && !still && s.stream.some((q) => q.id === o.id && Math.abs(q.at - now.at) < .1 && pop * q.v < 1.2);  // 음표가 닿은 뒤에 말한다
      if (!coming) bubble(x, y, now.st === "limit" ? `${now.label} zZ` : now.label, { dot: now.st === "work", fill: FILL[now.st], pop: now.st === "work" && o.id !== "archon" ? pop - 1.2 : pop });
    }
    if (s.count) bubble(...CHAIR, `${s.word} ${s.count}건`, { fill: "#ff8a7d", pop: clock - s.counted });
    const party = clock - s.party;
    if (!still && party < 6) for (let i = 0; i < 16; i++) { const u = (party * .5 + i * .137) % 1; star(1580 + (i & 1 ? 1 : -1) * (150 + u * 260 + i * 6), 500 - i * 9 - u * 170 + u * u * 280, 16, (1 - u) * .95 * clamp(6 - party)); }
    if (names) for (const o of NAMED) {
      const fs = Math.max(24, 13 * dpr / k), r = away(o) && rect(o), [x, y] = r ? [(r[0] + r[2]) / 2, r[3] + fs * .35] : TAG[o.id] ?? [o.foot[0], o.foot[1] + fs * .35], h = fs * 1.45;
      g.font = `${fs}px ${FONT}`;
      const w = g.measureText(o.c.name).width + fs;
      g.beginPath(); g.roundRect(x - w / 2, y - h / 2, w, h, h / 2); g.fillStyle = o.id === "archon" ? "#ffc93c" : o.id === "neo" ? "#bfe6ff" : INK; g.fill();
      g.fillStyle = o.c.core ? INK : "#fff"; g.textAlign = "center"; g.textBaseline = "middle"; g.fillText(o.c.name, x, y + fs * .05);
    }
  }
  /** 냥이를 가리키면 네오에게서 그 냥이로, 네오를 가리키면 모두에게 가는 빛. 사람이 가리킨 동안만 있고 기록과 관계없다 */
  function beam(o, a = 1) {
    const [x0, y0] = WALK.neo.book, r = rect(o), x1 = (r[0] + r[2]) / 2, y1 = (r[1] + r[3]) / 2, far = Math.hypot(x1 - x0, y1 - y0), mx = (x0 + x1) / 2, my = (y0 + y1) / 2 - 60 - far * .14;
    g.save(); g.lineCap = "round"; g.globalAlpha = a;
    for (const [w, c] of [[13, "rgba(89,183,255,.28)"], [4.5, "#8fd2ff"], [1.6, "#fff"]]) { g.lineWidth = w; g.strokeStyle = c; g.beginPath(); g.moveTo(x0, y0); g.quadraticCurveTo(mx, my, x1, y1); g.stroke(); }
    if (!still) for (let i = 0; i < 3; i++) { const u = (clock * .55 + i / 3) % 1, v = 1 - u; g.beginPath(); g.arc(v * v * x0 + 2 * v * u * mx + u * u * x1, v * v * y0 + 2 * v * u * my + u * u * y1, 6, 0, TAU); g.fillStyle = "#fff"; g.fill(); g.lineWidth = 2; g.strokeStyle = SKY; g.stroke(); }
    g.restore();
  }
  /** 먼 것부터. 책상에 앉은 다섯은 일어선 발의 자리, 이지스와 나머지는 테두리의 아래 끝, 걷는 냥이는 발의 y */
  const depth = (o) => { const w = away(o); return w ? along(w.way, w.s).y : o.c.walks && o.id !== "aegis" ? WALK.home[o.id][1] : o.r[3]; };
  function draw() {
    if (!img || over) return;
    frames++;
    s.stream = s.stream.filter((x) => (clock - x.at) * x.v < 4);  // 지나간 것은 버려 오래 켜 두어도 늘지 않게
    s.paper = s.paper.filter((p) => p.back !== undefined ? clock - p.back < 2 : !p.end || clock - p.at < p.d);
    s.burst = s.burst.filter((b) => clock - b.at < .8);
    g.setTransform(1, 0, 0, 1, 0, 0); g.clearRect(0, 0, canvas.width, canvas.height); g.setTransform(k, 0, 0, k, -VX * k, -VY * k); g.imageSmoothingQuality = "medium";
    board();
    for (const o of CAST) put(away(o) ? seats.get(o.id) : cuts.get(o.id).plate);  // 빈자리부터 모두 깔고, 그 위에 냥이를 먼 순서로 그린다
    drawNet(g, clock, born.length, (i) => clock - born[i], still);
    if (held?.id === "neo") for (const o of NAMED) if (o !== held) beam(o, .8);
    for (const [o] of CAST.map((o) => [o, depth(o)]).sort((a, b) => a[1] - b[1])) { const w = away(o); if (w) walker(o, w); else cat(o); }
    if (held && held.id !== "neo") beam(held);
    gifts(); papers(); streams(); talk(); onPaint?.();
  }

  // ── 돌리기 ── 화면에 안 보이거나 멈춰 두면 돌지 않는다
  const live = () => on && !still && seen && !document.hidden && img && !over;
  /** 옮겨 가는 것이 있는가: 걸음, 음표, 서류, 폴짝, 말풍선이 뜨는 순간. 숨쉬기와 꼬리처럼 느린 움직임뿐이면 절반만 그려도 눈에 차이가 없다.
      드는 값은 거의 모두 브라우저가 한 장을 화면에 올리는 데 있어(tests/bench/cost.py) 그리는 횟수가 곧 CPU다 */
  function lively() {
    if (held || s.stream.length || s.burst.length || clock - s.party < 7.5 || clock - s.counted < .5) return true;
    if (s.paper.some((p) => p.back !== undefined || clock >= p.at - .1 && clock < p.at + p.d) || Object.values(s.walk).some((w) => !w.at || w.at === "neo" || w.to !== w.at || w.want !== w.at)) return true;
    return CAST.some((o) => {
      const c = s.cat[o.id], t = clock - Math.max(c.at, s.walk[o.id]?.sat ?? LONG_AGO);
      return c.st === "stuck" || clock - c.at < 2 || clock - (s.hop[o.id] ?? LONG_AGO) < 1.2 && clock > s.hop[o.id] - .1 || c.flash && clock < c.flash.end || c.st === "work" && o.id !== "archon" && t > 3.9 && (t - 4) % 5 < 2.7;
    });
  }
  /** 다음에 그릴 때까지 브라우저를 깨우지 않는다. 음수는 기다리는 시계의 번호 */
  function next() { raf = -setTimeout(() => { raf = requestAnimationFrame(tick); }, 1000 / (lively() ? FPS : CALM) - 10); }
  function halt() { if (raf < 0) clearTimeout(-raf); else cancelAnimationFrame(raf); raf = 0; }
  function tick(now) {
    raf = 0;
    if (!live()) { last = 0; return; }
    const dt = last ? Math.min(200, now - last) / 1000 : 0;
    last = now; clock += dt;
    stroll();
    for (const w of Object.values(s.walk)) stride(w, dt);
    shine += (bright() - shine) * Math.min(1, dt * 3);
    draw();
    next();
  }
  /** 구슬을 건넬 때와 설계를 맡았을 때 책이 밝아진다 */
  const bright = () => s.cat.neo.st === "work" || Object.values(s.walk).some((w) => w.at === "neo") ? 1 : 0;
  // 가려진 탭에서는 걷지 않고 있을 곳에 둔다. 스크롤로 잠깐 안 보일 때는 시간만 멈췄다가 이어 걷는다
  const wake = () => { if (document.hidden || still) rest(); if (live() && !raf) { last = 0; raf = requestAnimationFrame(tick); } };
  function size() {
    const w = Math.min(VW, Math.round(canvas.clientWidth * Math.min(2, devicePixelRatio || 1)));  // 그림보다 촘촘하게 그릴 까닭이 없다
    if (!w || !img || over || canvas.width === w) return;
    canvas.width = w; canvas.height = Math.round(w * VH / VW); k = w / VW; dpr = w / canvas.clientWidth;
    build(); draw();
  }
  const watch = new IntersectionObserver(([e]) => { seen = e.isIntersecting; wake(); }), fit = new ResizeObserver(size);
  document.addEventListener("visibilitychange", wake);
  const load = (i, url) => new Promise((ok, no) => { i.onload = () => ok(i); i.onerror = () => no(new Error("사무실 그림을 읽지 못했습니다. 새로 고침하세요")); i.src = url; });

  return {
    get frames() { return frames; }, get moving() { return Boolean(live()); },
    async start(src) {
      const got = await Promise.all([load(picture, src), load(new Image(), atlasSrc), load(new Image(), walkSrc)]);
      await Promise.all(got.map((i) => i.decode?.())).catch(() => {});
      if (over) return;
      [img, atlas, steps] = got;
      watch.observe(canvas); fit.observe(canvas); size(); wake();
    },
    act(acts, quiet = false) {
      at = quiet || !live() ? LONG_AGO : clock;
      for (const [what, ...args] of acts) if (!(at === LONG_AGO && ["flash", "stream", "paper", "party"].includes(what))) DO[what](...args);
      if (at === LONG_AGO) { for (const id of new Set(acts.filter((a) => a[0] === "job").map((a) => a[1]))) if (s.walk[id]) snap(s.walk[id]); shine = bright(); }
      if (!live()) draw();
    },
    /** 장면의 빠르기. 다음 장면까지의 시간이 줄면 걸음도 그만큼 빨라져야 다녀올 수 있다 */
    pace(v) { pace = v; },
    /** 네오의 지식 그물에 켜진 점의 수 */
    net(n) { n = Math.min(n, DOTS); if (n === born.length) return; born = Array.from({ length: n }, (_, i) => born[i] ?? (live() ? clock : LONG_AGO)); if (!live()) draw(); },
    /** 사무실이 쉬고 있는가. 쉴 때만 책을 보러 나서고, 일이 들어오면 나섰던 냥이도 돌아온다 */
    free(v) { if (v === idle) return; idle = v; nextOut = clock + 6; if (!v) for (const w of out()) if (w.free) w.free = 1; },
    strolling: (id) => Boolean(s.walk[id]?.free),
    count(n, word) { if (n !== s.count || word !== s.word) { if (n > s.count) s.counted = live() ? clock : LONG_AGO; Object.assign(s, { count: n, word }); if (!live()) draw(); } },
    reset() { s = fresh(); born = []; draw(); },
    play(v) { on = v; wake(); draw(); }, quiet(v) { still = v; shine = bright(); wake(); draw(); }, names(v) { names = v; draw(); },
    at(x, y) {
      const u = canvas.clientWidth / VW, a = x / u + VX, b = y / u + VY;
      let best = null, d = 1e9;
      for (const o of NAMED) { const [x0, y0, x1, y1] = rect(o), q = Math.hypot(a - (x0 + x1) / 2, b - (y0 + y1) / 2); if (a > x0 - 14 && a < x1 + 14 && b > y0 - 14 && b < y1 + 14 && q < d) { d = q; best = o.id; } }
      return best;
    },
    where(id) { const u = canvas.clientWidth / VW, o = BY[id], r = rect(o); return [(head(o)[0] - VX) * u, (r[1] - VY) * u, (r[3] - VY) * u]; },
    hold(id) { const o = id ? BY[id] : null; if (held !== o) { held = o; if (!live()) draw(); } },
    /** 이 냥이가 지금 하는 일. 여러 작업을 함께 맡고 있으면 급한 것부터. */
    doing(id) { const c = s.cat[id]; return { st: c.st, jobs: [...c.jobs.values()].reverse().sort((a, b) => RANK.indexOf(a.st) - RANK.indexOf(b.st)) }; },
    close() { over = true; halt(); watch.disconnect(); fit.disconnect(); document.removeEventListener("visibilitychange", wake); cuts.clear(); seats.clear(); for (const f of FRONT) f.cut = null; canvas.width = canvas.height = 0; img = atlas = steps = glow = null; },
  };
}
