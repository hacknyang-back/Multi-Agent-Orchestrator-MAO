// 걷는 냥이의 길과 그림, 네오의 빛. 언제 어디로 갈지는 여기서 정하지 않는다(office-story.js의 기록이 정한다).
import { WALK } from "/office-walk-parts.js";
const TAU = Math.PI * 2;
/** 걷는 빠르기(초당 점), 네오 앞에서 구슬을 받는 시간, 다녀오는 시간의 한도(초), 캣타워에서 뛰는 높이 */
export const PACE = 240, GIFT = .8, MOST = 6, LEAP = 90;

/** 제자리에서 갈 곳까지의 길: 점의 목록. to는 "neo", "moon"(내 책상), "shelf"(서재의 책장), turn은 먼저 온 냥이의 수 */
export function wayTo(id, to, turn = 0) {
  const at = (n) => WALK.node[n], line = WALK.spot[to], by = to === "moon" ? WALK.desk[id] : [...WALK.way[id], ...(to === "shelf" ? WALK.aisle : [])];
  return [WALK.home[id], ...by.map(at), at(line[Math.min(turn, line.length - 1)])];
}
const gap = (a, b) => Math.hypot(b[0] - a[0], b[1] - a[1]);
/** 점 p가 선분 ab 위에 있는가(3점까지는 같은 자리로 본다) */
function onLeg(a, b, p) {
  const d = gap(a, b), u = d ? Math.max(0, Math.min(1, ((p[0] - a[0]) * (b[0] - a[0]) + (p[1] - a[1]) * (b[1] - a[1])) / (d * d))) : 0;
  return gap([a[0] + (b[0] - a[0]) * u, a[1] + (b[1] - a[1]) * u], p) < 3;
}
export const length = (way) => way.reduce((s, p, i) => i ? s + gap(way[i - 1], p) : 0, 0);
/** wayTo와 같은 길. 서는 곳을 지나쳤다가 되돌아오게 되면(neo2) 지나는 길에 선다 */
export function trail(id, to, turn = 0) {
  const way = wayTo(id, to, turn), end = way.at(-1), i = way.findIndex((p, j) => j && onLeg(way[j - 1], p, end));
  return [...way.slice(0, i), end];
}
/** 제자리에서 시작하는 두 길이 갈라지는 곳: 거기까지의 거리. 이보다 가까이 있으면 두 길의 자리가 같다 */
export function fork(a, b) {
  let s = 0, far = 0;
  for (let i = 1; i < a.length; i++) {
    for (const p of b) if (onLeg(a[i - 1], a[i], p)) far = Math.max(far, s + gap(a[i - 1], p));
    s += gap(a[i - 1], a[i]);
    if (b.some((p, j) => j && onLeg(b[j - 1], p, a[i]))) far = Math.max(far, s);
  }
  return Math.min(far, s);
}
/** 네오에게 다녀오기: 빠르기와 걸리는 시간. 먼 냥이는 한도에 맞춰 빨리 걷는다 */
export function errand(id) {
  const d = 2 * length(trail(id, "neo")), v = Math.max(PACE, d / (MOST - GIFT));
  return { v, secs: d / v + GIFT };
}
/** 책을 보러 갈 때는 천천히 걷는다. 멀리 사는 이지스만 조금 서두른다 */
export const amble = (id) => id === "aegis" ? 280 : 200;
/** 두 냥이의 발이 이만큼 가까우면 몸이 겹친다(1보다 작으면 겹침) */
export const close = (a, b) => Math.hypot((a.x - b.x) / 100, (a.y - b.y) / 55);
/** 길에서 s만큼 간 자리와 가는 쪽. 되돌아올 때는 길을 뒤집어 넘긴다 */
export function along(way, s) {
  for (let i = 1; i < way.length; i++) {
    const [a, b] = [way[i - 1], way[i]], d = Math.hypot(b[0] - a[0], b[1] - a[1]);
    if (s <= d || i === way.length - 1) { const u = Math.min(1, s / d); return { x: a[0] + (b[0] - a[0]) * u, y: a[1] + (b[1] - a[1]) * u, left: b[0] < a[0], up: b[1] < a[1], leg: i }; }
    s -= d;
  }
}
/** 발이 x에 있을 때 가구의 바닥선. 발의 y가 이보다 작으면 가구가 냥이 앞이다 */
export function floorAt(base, x) {
  let i = 0;
  while (i < base.length - 4 && x > base[i + 2]) i += 2;
  return base[i + 1] + (x - base[i]) * (base[i + 3] - base[i + 1]) / (base[i + 2] - base[i]);
}
/** 걷는 냥이 하나. o = { id, x, y, left, up, far: 걸은 거리, lift: 뛰어오른 높이, ring: 가리켰을 때 두르는 테두리의 두께(화면의 점) }. 네 장이면 1234, 두 장이면 번갈아 */
export function drawCat(g, sheet, o) {
  const set = WALK.cats[o.id][o.up ? "back" : "front"], z = WALK.scale, step = o.far / 26, [ax, ay, w, h, mid] = set[Math.floor(step) % set.length], bob = Math.abs(Math.sin(step * Math.PI / 2)) * 2.5 + (o.lift ?? 0);
  g.save(); g.translate(o.x, o.y);
  g.fillStyle = `rgba(40,30,70,${.2 * Math.max(0, 1 - (o.lift ?? 0) / 40)})`; g.beginPath(); g.ellipse(0, -4, 46, 14, 0, 0, TAU); g.fill();  // 뜨면 그림자가 옅어진다
  if (o.left) g.scale(-1, 1);
  const draw = () => g.drawImage(sheet, ax, ay, w, h, -mid, 3 - h / z - bob, w / z, h / z);
  if (o.ring) { g.shadowColor = "#ffc93c"; for (let i = 0; i < 8; i++) { g.shadowOffsetX = Math.cos(i * TAU / 8) * o.ring; g.shadowOffsetY = Math.sin(i * TAU / 8) * o.ring; draw(); } g.shadowColor = "transparent"; }
  draw();
  g.restore();
}
/** 네오의 책에서 피어나는 빛. 작은 그림에 한 번만 그려 두고 크게 늘려 쓴다(늘리면 가장자리가 부드럽다) */
export function makeGlow() {
  return [0, 1].map((odd) => {
    const c = document.createElement("canvas"), g = c.getContext("2d"), n = 56;
    c.width = c.height = n;
    [["#8df0dc", "#c3a6ff", "#ffd36e"], ["#8fc8ff", "#ffa8d8"]][odd].forEach((hue, i) => {
      const m = -Math.PI / 2 + (i * 2 + odd - 2) * .62, p = g.createRadialGradient(n / 2, n / 2, 4, n / 2, n / 2, n / 2 - 2);
      p.addColorStop(0, hue); p.addColorStop(.6, hue + "b0"); p.addColorStop(1, hue + "00");
      g.fillStyle = p; g.globalAlpha = .3;
      for (const w of [.16, .28, .4, .52, .64]) { g.beginPath(); g.moveTo(n / 2, n / 2 + 3); g.arc(n / 2, n / 2, n / 2 - 2, m - w, m + w); g.closePath(); g.fill(); }  // 겹칠수록 가운데가 진하다
    });
    return c;
  });
}
/** 몸보다 먼저 그린다. t는 시각, a는 세기(0~1). 두 장이 번갈아 밝아져 일렁인다 */
export function drawGlow(g, glow, t, a) {
  const [x, y] = WALK.neo.book, r = 215;
  g.save();
  glow.forEach((c, i) => { g.globalAlpha = a * (.62 + .2 * Math.sin(t * 1.6 + i * Math.PI)); g.drawImage(c, x - r, y - r, r * 2, r * 2); });
  g.restore();
}
// 네오의 머리 위에 뜨는 지식 그물. 점은 앞의 것부터 켜지고, 어느 점이든 먼저 켜진 점과 이어져 있다. [가운데에서 x, y (-1~1)]
const DOT = [[-.05, -.12], [-.4, .06], [.36, .16], [-.3, -.36], [-.42, .52], [.52, -.62], [-.62, -.5], [-.88, .02], [.3, .68], [.88, -.4], [.66, -.12], [.98, .1], [.78, .5], [-.86, .6], [-.12, -.72]];
const LINK = [[0, 1], [0, 2], [0, 3], [1, 4], [2, 4], [0, 5], [2, 5], [1, 6], [3, 6], [1, 7], [6, 7], [0, 8], [2, 8], [2, 9], [5, 9], [9, 10], [10, 11], [2, 12], [11, 12], [4, 13], [7, 13], [0, 14], [3, 14]];
const NET = { x: 2446, y: 658, rx: 146, ry: 90 }, WIRES = DOT.map((_, i) => LINK.filter((l) => l.includes(i)).length);
export const DOTS = DOT.length;
/** 냥이들보다 먼저 그린다. n은 켜진 점의 수, grown(i)는 점 i가 켜진 지 몇 초인가, still이면 멈춘 모습 */
export function drawNet(g, t, n, grown, still) {
  const at = (i) => [NET.x + DOT[i][0] * NET.rx + (still ? 0 : Math.sin(t * .5 + i * 1.7) * 5), NET.y + DOT[i][1] * NET.ry + (still ? 0 : Math.cos(t * .42 + i * 2.3) * 5)], age = (i) => still ? 1 : Math.max(0, Math.min(1, grown(i) / .9));
  g.save(); g.lineCap = "round";
  const haze = g.createRadialGradient(NET.x, NET.y, 10, NET.x, NET.y, 165);
  haze.addColorStop(0, "rgba(40,34,92,.62)"); haze.addColorStop(.62, "rgba(48,44,112,.42)"); haze.addColorStop(1, "rgba(60,60,140,0)");
  g.save(); g.translate(NET.x, NET.y); g.scale(1, .68); g.translate(-NET.x, -NET.y); g.fillStyle = haze; g.beginPath(); g.arc(NET.x, NET.y, 165, 0, TAU); g.fill(); g.restore();
  for (const [w, c] of [[6, "rgba(89,183,255,.34)"], [2.1, "#d6efff"]]) {
    g.lineWidth = w; g.strokeStyle = c; g.beginPath();
    for (const [i, j] of LINK) if (i < n && j < n) { const a = at(i), b = at(j), u = Math.min(age(i), age(j)); g.moveTo(...a); g.lineTo(a[0] + (b[0] - a[0]) * u, a[1] + (b[1] - a[1]) * u); }
    g.stroke();
  }
  for (let i = 0; i < n; i++) {
    const [x, y] = at(i), old = grown(i), r = (6.4 + WIRES[i] * .9) * (!still && old < 1.6 ? 1 + 1.6 * (1 - old / 1.6) : 1) * (still ? 1 : 1 + .1 * Math.sin(t * 2 + i));
    g.globalAlpha = .4; g.fillStyle = "#59b7ff"; g.beginPath(); g.arc(x, y, r * 2, 0, TAU); g.fill(); g.globalAlpha = 1;
    g.fillStyle = "#f4fbff"; g.beginPath(); g.arc(x, y, r, 0, TAU); g.fill(); g.lineWidth = 2; g.strokeStyle = i % 3 ? "#59b7ff" : "#9b7be0"; g.stroke();
  }
  g.restore();
}
/** 지식 구슬 */
export function drawOrb(g, x, y, t, hue = "#a98bff", r = 14) {
  g.save();
  let p = g.createRadialGradient(x, y, r * .5, x, y, r * 2.3); p.addColorStop(0, "#fffdf0dd"); p.addColorStop(.4, hue + "88"); p.addColorStop(1, hue + "00"); g.fillStyle = p; g.beginPath(); g.arc(x, y, r * 2.3, 0, TAU); g.fill();
  p = g.createRadialGradient(x - r * .35, y - r * .4, r * .1, x, y, r); p.addColorStop(0, "#fff"); p.addColorStop(.35, "#fffaf0"); p.addColorStop(1, hue); g.fillStyle = p; g.beginPath(); g.arc(x, y, r, 0, TAU); g.fill(); g.lineWidth = 2.2; g.strokeStyle = "#4b3a7a"; g.stroke();
  g.fillStyle = hue; g.beginPath(); for (let k = 0; k < 8; k++) { const q = k & 1 ? r * .2 : r * .62, e = k * Math.PI / 4 + Math.sin(t) * .2; g.lineTo(x + Math.sin(e) * q, y - Math.cos(e) * q); } g.closePath(); g.fill();
  g.restore();
}
