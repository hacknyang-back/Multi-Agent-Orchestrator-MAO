// 정해진 그림 위에 얹는 움직임. 그림은 <img>가 보여 주고, 이 캔버스는 움직이는 것만 그린다.
// 냥이는 다시 그리지 않는다. 그림에서 테두리대로 오려(office-parts.js) 아주 조금 늘이고 기울일 뿐이다.
// 말풍선, 음표, 쪽지, 서류는 모두 원장의 기록에서 나온다(office-story.js). 기록과 관계없는 움직임은 숨쉬기, 눈 깜빡임, 꼬리뿐이다.
import { PARTS } from "/office-parts.js";
import { CATS } from "/office-story.js";

export const W = 2336, H = 1752;
const FPS = 20, INK = "#3b2519", TAU = Math.PI * 2, LONG_AGO = -99;
const TIP = [1074, 409], DESK = [[1382, 1262], [1424, 1240]], CHAIR = [1512, 1222], BOARD = [905, 470];  // 지휘봉 끝, 내 책상, 내 의자, 진행판으로 가는 길목
const HUE = ["#a75fb4", "#3d9bd1", "#26a59b", "#ef8745", "#e5649c"], TONE = ["yellow", "blue", "pink", "violet"], SLOTS = 6;
const HEAD = { scout: [1258, 628], phone: [1358, 1094], neo: [1802, 820], archon: [930, 372], camera: [866, 1012] };  // 말풍선이 설 곳. 그림에 이미 있는 말풍선은 새 말풍선이 덮는다
const TAG = { dock: [1390, 668] };  // 옆 냥이의 말풍선에 가리는 이름표만 옮긴다
const RANK = ["wait", "stuck", "work", "limit", "pause", "rest"];  // 한 냥이가 여러 작업에 있을 때 보여 줄 순서
const FILL = { wait: "#ffe9a8", stuck: "#ffd5cf", limit: "#dfe3f6", pause: "#ece7e0" };
const LID = { neo: "#4a3350", prompt: "#9bf08a", dock: "#9fe0ff", cube: "#b996ff", rescue: "#ffb765", loupe: "#ffe27a", scout: "#7fe0f5", snap: "#7fe6e8", aegis: "#ff8d86" };  // 감은 눈의 색. 뜬 눈에서 잰 색을 밝힌 것(네오는 렌즈가 밝아 어둡게)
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
/** 냥이마다 그림에서의 자리: 몸, 꼬리, 팔의 테두리와 축, 눈, 말풍선 자리 */
const CAST = Object.entries(CATS).map(([id, c], i) => {
  const q = PARTS.path[c.part], r = bounds(q.body);
  const o = { id, c, i, box: PARTS.box[c.part], body: outline(q.body), r, foot: [(r[0] + r[2]) / 2, r[3] - 3], head: HEAD[c.part] ?? [(r[0] + r[2]) / 2, r[1] - 2], beat: i * 1.7 % 5,
    eyes: [PARTS.box[`${c.part}.eye0`], PARTS.box[`${c.part}.eye1`]].filter(Boolean) };
  if (q.tail) {
    const t = bounds(q.tail), low = [];
    for (let j = 0; j < q.tail.length; j += 2) if (q.tail[j + 1] > t[3] - (t[3] - t[1]) * .16) low.push([q.tail[j], q.tail[j + 1]]);
    Object.assign(o, { tail: outline(q.tail), tr: t, tp: low.reduce((s, p) => [s[0] + p[0] / low.length, s[1] + p[1] / low.length], [0, 0]) });
  }
  if (q.arm) Object.assign(o, { arm: outline(q.arm), ar: bounds(q.arm), ap: [1015, 486] });
  return o;
});
const BY = Object.fromEntries(CAST.map((o) => [o.id, o]));

/** picture: 바탕 그림 <img>. 같은 그림을 두 번 펼쳐 두지 않으려고 그 요소에서 바로 오린다. */
export function createPaint({ canvas, picture, atlasSrc, onPaint }) {
  const g = canvas.getContext("2d"), box = PARTS.box;
  let img = null, atlas = null, k = 1, dpr = 1, clock = 0, on = true, still = false, names = false, held = null, raf = 0, last = 0, acc = 0, frames = 0, seen = true, over = false;
  let s = fresh();

  function fresh() {
    return { cat: Object.fromEntries(CAST.map((o) => [o.id, { jobs: new Map(), st: "rest", label: "", at: LONG_AGO, flash: null }])), note: new Map(), stream: [], paper: [], ask: new Map(), hop: {}, party: LONG_AGO, count: 0, word: "승인", counted: LONG_AGO };
  }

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
    stream(id) { s.stream.push({ id, at }); },
    paper(from, to) { s.paper.push({ a: BY[from].head, b: to ? BY[to].head : BOARD, at: at + (to ? 0 : 1.2), d: 1.8, end: true }); },
    ask(id, who) { const p = { a: BY[who].head, b: DESK[s.ask.size & 1], at, d: 1.3 }; s.ask.set(id, p); s.paper.push(p); },
    answer(id, ok) { const p = s.ask.get(id); if (p) { p.back = at; p.ok = ok; s.ask.delete(id); } },
    note(key, n) {
      const o = s.note.get(key);
      if (!n) { s.note.delete(key); return seat(); }
      if (!o) { s.note.set(key, { ...n, from: n.col, at, slot: -1 }); return seat(); }
      if (o.col !== n.col) Object.assign(o, { from: o.col, at });
      Object.assign(o, n);
    },
    party() { s.party = at; for (const o of CAST) if (!o.c.nap) s.hop[o.id] = at + o.r[0] / W * 1.4; },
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
  const copy = (q, [x, y, w, h]) => { const f = img.naturalWidth / W; q.drawImage(img, x * f, y * f, w * f, h * f, x, y, w, h); };
  const square = (b) => [b[0], b[1], b[0] + b[2], b[1] + b[3]];
  function build() {
    for (const o of CAST) {
      const b = o.box, [plate, p] = cut(square(b), 0), made = { plate };  // 뒤에 메운 바탕: 냥이 테두리 안쪽만
      for (const a of [o.body, o.tail, o.arm]) if (a) { p.fill(a); p.lineWidth = 3.4; p.lineJoin = "round"; p.stroke(a); }
      p.globalCompositeOperation = "source-in"; p.drawImage(atlas, b[4], b[5], b[2], b[3], b[0], b[1], b[2], b[3]);
      for (const [name, r] of [["body", o.r], ["tail", o.tr], ["arm", o.ar]]) if (o[name]) { const [one, q] = cut(r, 3); q.save(); q.clip(o[name]); copy(q, b); q.restore(); made[name] = one; }
      made.eyes = o.eyes.map((e) => { const [one, q] = cut(square(e), 0); copy(q, e); return one; });
      cuts.set(o.id, made);
    }
  }
  const put = (one) => g.drawImage(one.c, one.x, one.y, one.w, one.h);

  // ── 냥이 ──
  const hop = (dt) => dt > 0 && dt < 1.1 ? Math.abs(Math.sin(dt / 1.1 * TAU)) * (1 - dt / 1.1) : 0;
  function cat(o) {
    const now = s.cat[o.id], made = cuts.get(o.id), c = clock + o.beat, sleepy = o.c.nap || now.st === "limit";
    let up = 1 + (sleepy ? .017 : .011) * (.5 - .5 * Math.cos(c / (sleepy ? 4.6 : 3.4) * TAU)), lean = 0, wag = Math.sin(c * 1.5) * 3.5;
    if (now.st === "work") { up += (c % 2.6 < 1.9 ? Math.abs(Math.sin(c * 7.5)) : 0) * .012; wag = Math.sin(c * 3.2) * 6; }
    if (now.st === "wait") { lean = Math.sin(c * 1.8) * 1.3; wag = Math.sin(c * 2.2) * 5; }
    if (now.st === "stuck") { lean = c % 1.8 < .8 ? Math.sin(c * 26) * 1.3 : 0; wag = Math.sin(c * 9) * 5; }
    if (o.id === "access") { lean = Math.sin(c * 3.4) * 2.2; wag = Math.sin(c * 5) * 8; }
    if (o.id === "atlas") lean += Math.sin(c * 2.4) * .8;
    if (s.hop[o.id] !== undefined) up += hop(clock - s.hop[o.id]) * .075;
    if (still) { up = 1; lean = 0; wag = 0; }
    put(made.plate);
    if (made.tail) { g.save(); g.translate(...o.tp); g.rotate(wag * Math.PI / 180); g.translate(-o.tp[0], -o.tp[1]); put(made.tail); g.restore(); }
    g.save(); g.translate(...o.foot); g.rotate(lean * Math.PI / 180); g.scale(1 - (up - 1) * .35, up); g.translate(-o.foot[0], -o.foot[1]);
    if (held === o) { g.strokeStyle = "#ffc93c"; g.lineWidth = 13; g.lineJoin = "round"; g.stroke(o.body); }
    put(made.body);
    if (o.eyes.length && (!still || now.st === "limit")) blink(o, made, now, c);
    if (made.arm) {
      const lead = s.stream.some((x) => clock - x.at < 3) ? 11 : 4.5;
      g.translate(...o.ap); g.rotate((still ? 0 : Math.sin(clock * (lead > 5 ? 5.2 : 2.1)) * lead - lead * .35) * Math.PI / 180); g.translate(-o.ap[0], -o.ap[1]); put(made.arm);
    }
    g.restore();
    if (now.st === "stuck") for (const d of [0, .5]) {  // 땀방울
      const u = still ? .4 + d * .3 : (clock * .9 + d) % 1, x = o.r[2] - 14 + u * 16, y = o.r[1] + 22 - Math.sin(u * 3) * 14 + d * 20;
      g.globalAlpha = 1 - u * u; g.beginPath(); g.moveTo(x, y - 11); g.quadraticCurveTo(x + 9, y + 3, x, y + 7); g.quadraticCurveTo(x - 9, y + 3, x, y - 11);
      g.fillStyle = "#7fd0f5"; g.fill(); g.lineWidth = 3; g.strokeStyle = INK; g.stroke(); g.globalAlpha = 1;
    }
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
      g.beginPath(); g.arc(e[0] + e[2] / 2, e[1] + e[3] - tall * .6, Math.min(8, e[2] * .45), .5, Math.PI - .5); g.lineWidth = 3.6; g.lineCap = "round"; g.strokeStyle = LID[o.id]; g.stroke();
    });
  }

  // ── 음표 빛줄기 ── 일을 맡은 냥이에게만 간다
  function way(o) {
    const x = o.head[0], y = o.head[1] + 12, dx = x - TIP[0], dy = y - TIP[1], far = Math.hypot(dx, dy);
    const a = dx > 0 ? [TIP[0] + dx * .22 + 40, TIP[1] - 60 + dy * .1] : dy < 60 ? [1010, 190] : [1270, 640], b = dx > 0 ? [x - dx * .12, y - 90 - far * .16] : dy < 60 ? [720, 170] : [x + 150, y - 190];
    return (u) => { const v = 1 - u, q = v * v * v, r = 3 * v * v * u, t = 3 * v * u * u, w = u * u * u; return [q * TIP[0] + r * a[0] + t * b[0] + w * x, q * TIP[1] + r * a[1] + t * b[1] + w * y]; };
  }
  function tune(x, y, i, z, a = 1, r = 0) {
    g.save(); g.translate(x, y); g.rotate(r); g.scale(z, z); g.globalAlpha = a; g.lineJoin = "round"; g.strokeStyle = "#fffdf2"; g.lineWidth = 7;
    g.stroke(NOTE[i % 2]); g.fillStyle = HUE[i % 5]; g.fill(NOTE[i % 2]); g.restore();
  }
  function star(x, y, r, a) {
    g.globalAlpha = a; g.beginPath();
    for (let i = 0; i < 8; i++) { const q = i & 1 ? r * .3 : r, z = i * Math.PI / 4; g.lineTo(x + Math.sin(z) * q, y - Math.cos(z) * q); }
    g.closePath(); g.fillStyle = "#fff6b8"; g.fill(); g.lineWidth = 2; g.strokeStyle = "#f0b83a"; g.stroke(); g.globalAlpha = 1;
  }
  function streams() {
    if (still) return;
    for (const one of s.stream) {
      const dt = clock - one.at, pos = way(BY[one.id]), head = ease(clamp(dt / 1.5)), tail = ease(clamp((dt - 2.4) / 1.5)), N = 44;
      if (tail >= 1) continue;
      g.lineCap = "round";
      for (const [w, col] of [[9, "rgba(255,255,240,.34)"], [3, "#f6c437"]]) {
        g.lineWidth = w; g.strokeStyle = col; g.beginPath();
        for (let l = -1.5; l <= 1.5; l++) for (let i = 0; i <= N; i++) {
          const u = mix(tail, head, i / N), [x, y] = pos(u), [x2, y2] = pos(Math.min(1, u + .01)), d = Math.hypot(x2 - x, y2 - y) || 1, pinch = Math.sin(Math.PI * clamp(u * 1.04 + .02)), f = l * 11 * pinch + Math.sin(u * 9 - clock * 4) * 9 * pinch;
          g[i ? "lineTo" : "moveTo"](x - (y2 - y) / d * f, y + (x2 - x) / d * f);
        }
        g.stroke();
      }
      for (let i = 0; i < 6; i++) { const u = dt / 2.6 - i * .13; if (u <= tail || u >= head) continue; const [x, y] = pos(u); tune(x, y + Math.sin(clock * 5 + i) * 9, i, 1.35, clamp(Math.min(u, 1 - u) * 9), Math.sin(clock * 3 + i) * .16); }
      if (head >= 1) { const [x, y] = BY[one.id].head; for (let i = 0; i < 5; i++) { const z = i * TAU / 5 + clock, r = 46 + (dt - 1.5) * 26; if (r < 100) star(x + Math.cos(z) * r, y + 60 + Math.sin(z) * r * .8, 13, clamp((100 - r) / 40)); } }
    }
    for (const o of CAST) {  // 일하는 동안에는 음표가 하나씩 이어진다
      const now = s.cat[o.id], t = clock - now.at;
      if (now.st !== "work" || o.id === "archon" || t < 4) continue;
      const dt = (t - 4) % 5, u = dt / 2.6;
      if (u <= 1) { const [x, y] = way(o)(u); tune(x, y + Math.sin(dt * 5) * 8, o.i + Math.floor(t / 5) % 10, 1.1, clamp(Math.min(u, 1 - u) * 7), Math.sin(dt * 4) * .2); }
    }
  }

  // ── 진행판, 서류, 말풍선 ──
  const cell = (col, slot) => { const x = [1080, 1142.5, 1206, 1270.5][col] + (slot & 1 ? 28.5 : 2); return [x, 290.3 + (x - 1082) * .5494 + 4 + (slot >> 1) * 25.5]; };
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
      if (v < 1 && !still) { const [x, y] = arc(p.b, p.a, ease(v)); sheet(x, y, 1.15, p.ok ? clamp((clock - p.back) / .22) : 0, Math.sin(v * Math.PI) * .3); }
    }
  }
  function bubble(x, y, text, o = {}) {
    const fs = Math.max(27, 14 * dpr / k);
    g.font = `${fs}px ${FONT}`;
    const w = g.measureText(text).width + fs * 1.25 + (o.dot ? fs * .7 : 0), h = fs * 1.72, tip = fs * .5, r = h / 2;
    x = clamp(x, w / 2 + 8, W - w / 2 - 8);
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
      const now = s.cat[o.id], pop = clock - now.at, [x, y] = o.head;
      if (now.st === "rest") { if (now.flash && !still && clock < now.flash.end) bubble(x, y, now.flash.label, { dot: true, pop: clock - now.flash.at }); continue; }
      const coming = now.st === "work" && !still && pop < 1.2 && s.stream.some((q) => q.id === o.id && Math.abs(q.at - now.at) < .1);  // 음표가 닿은 뒤에 말한다
      if (!coming) bubble(x, y, now.st === "limit" ? `${now.label} zZ` : now.label, { dot: now.st === "work", fill: FILL[now.st], pop: now.st === "work" && o.id !== "archon" ? pop - 1.2 : pop });
    }
    if (s.count) bubble(...CHAIR, `${s.word} ${s.count}건`, { fill: "#ff8a7d", pop: clock - s.counted });
    const party = clock - s.party;
    if (!still && party < 6) for (let i = 0; i < 16; i++) { const u = (party * .5 + i * .137) % 1; star(940 + (i & 1 ? 1 : -1) * (150 + u * 260 + i * 6), 500 - i * 9 - u * 170 + u * u * 280, 16, (1 - u) * .95 * clamp(6 - party)); }
    if (names) for (const o of CAST) {
      const fs = Math.max(24, 13 * dpr / k), [x, y] = TAG[o.id] ?? [o.foot[0], o.foot[1] + fs * .35], h = fs * 1.45;
      g.font = `${fs}px ${FONT}`;
      const w = g.measureText(o.c.name).width + fs;
      g.beginPath(); g.roundRect(x - w / 2, y - h / 2, w, h, h / 2); g.fillStyle = o.c.core ? "#ffc93c" : INK; g.fill();
      g.fillStyle = o.c.core ? INK : "#fff"; g.textAlign = "center"; g.textBaseline = "middle"; g.fillText(o.c.name, x, y + fs * .05);
    }
  }
  const order = [...CAST].sort((a, b) => a.r[3] - b.r[3]);
  function draw() {
    if (!img || over) return;
    frames++;
    s.stream = s.stream.filter((x) => clock - x.at < 4);  // 지나간 것은 버려 오래 켜 두어도 늘지 않게
    s.paper = s.paper.filter((p) => p.back !== undefined ? clock - p.back < 2 : !p.end || clock - p.at < p.d);
    g.setTransform(1, 0, 0, 1, 0, 0); g.clearRect(0, 0, canvas.width, canvas.height); g.setTransform(k, 0, 0, k, 0, 0); g.imageSmoothingQuality = "medium";
    board(); order.forEach(cat); papers(); streams(); talk(); onPaint?.();
  }

  // ── 돌리기 ── 화면에 안 보이거나 멈춰 두면 돌지 않는다
  const live = () => on && !still && seen && !document.hidden && img && !over;
  function tick(now) {
    raf = 0;
    if (!live()) { last = 0; return; }
    raf = requestAnimationFrame(tick);
    if (!last) last = now;
    acc += Math.min(200, now - last); last = now;
    if (acc < 1000 / FPS - 2) return;
    clock += acc / 1000; acc = 0;
    draw();
  }
  const wake = () => { if (live() && !raf) { last = 0; raf = requestAnimationFrame(tick); } };
  function size() {
    dpr = Math.min(2, devicePixelRatio || 1);
    const w = Math.round(canvas.clientWidth * dpr);
    if (!w || !img || over || canvas.width === w) return;
    canvas.width = w; canvas.height = Math.round(w * H / W); k = w / W;
    build(); draw();
  }
  const watch = new IntersectionObserver(([e]) => { seen = e.isIntersecting; wake(); }), fit = new ResizeObserver(size);
  document.addEventListener("visibilitychange", wake);
  const load = (i, url) => new Promise((ok, no) => { i.onload = () => ok(i); i.onerror = () => no(new Error("사무실 그림을 읽지 못했습니다. 새로 고침하세요")); i.src = url; });

  return {
    get frames() { return frames; }, get moving() { return Boolean(live()); },
    async start(src) {
      const got = await Promise.all([load(picture, src), load(new Image(), atlasSrc)]);
      await Promise.all(got.map((i) => i.decode?.())).catch(() => {});
      if (over) return;
      [img, atlas] = got;
      watch.observe(canvas); fit.observe(canvas); size(); wake();
    },
    act(acts, quiet = false) {
      at = quiet || !live() ? LONG_AGO : clock;
      for (const [what, ...args] of acts) if (!(at === LONG_AGO && ["flash", "stream", "paper", "party"].includes(what))) DO[what](...args);
      if (!live()) draw();
    },
    count(n, word) { if (n !== s.count || word !== s.word) { if (n > s.count) s.counted = live() ? clock : LONG_AGO; Object.assign(s, { count: n, word }); if (!live()) draw(); } },
    reset() { s = fresh(); draw(); },
    play(v) { on = v; wake(); draw(); }, quiet(v) { still = v; wake(); draw(); }, names(v) { names = v; draw(); },
    at(x, y) {
      const u = canvas.clientWidth / W, a = x / u, b = y / u;
      let best = null, d = 1e9;
      for (const o of CAST) { const [x0, y0, x1, y1] = o.r, q = Math.hypot(a - (x0 + x1) / 2, b - (y0 + y1) / 2); if (a > x0 - 14 && a < x1 + 14 && b > y0 - 14 && b < y1 + 14 && q < d) { d = q; best = o.id; } }
      return best;
    },
    /** 냥이 소개의 얼굴: 같은 그림에서 그 자리만 작게 옮긴다. */
    face(id, small) {
      const [x0, y0, x1, y1] = BY[id].r, z = Math.max(x1 - x0, y1 - y0) + 24, f = img.naturalWidth / W, q = small.getContext("2d");
      q.imageSmoothingQuality = "high"; q.drawImage(img, (x0 + x1 - z) / 2 * f, (y0 + y1 - z) / 2 * f, z * f, z * f, 0, 0, small.width, small.height);
    },
    where(id) { const u = canvas.clientWidth / W, o = BY[id]; return [o.head[0] * u, o.r[1] * u, o.r[3] * u]; },
    hold(id) { const o = id ? BY[id] : null; if (held !== o) { held = o; if (!live()) draw(); } },
    /** 이 냥이가 지금 하는 일. 여러 작업을 함께 맡고 있으면 급한 것부터. */
    doing(id) { const c = s.cat[id]; return { st: c.st, jobs: [...c.jobs.values()].reverse().sort((a, b) => RANK.indexOf(a.st) - RANK.indexOf(b.st)) }; },
    close() { over = true; cancelAnimationFrame(raf); watch.disconnect(); fit.disconnect(); document.removeEventListener("visibilitychange", wake); cuts.clear(); canvas.width = canvas.height = 0; img = atlas = null; },
  };
}
