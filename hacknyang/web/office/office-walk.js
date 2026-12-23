// 걷는 냥이의 길과 그림, 네오의 빛. 언제 어디로 갈지는 여기서 정하지 않는다(office-story.js의 기록이 정한다).
import { WALK } from "/office-walk-parts.js";
const TAU = Math.PI * 2;

/** 제자리에서 갈 곳까지의 길: 점의 목록. to는 "neo" 또는 "moon", turn은 먼저 온 냥이의 수 */
export function wayTo(id, to, turn = 0) {
  const at = (n) => WALK.node[n], line = WALK.spot[to], end = at(line[Math.min(turn, line.length - 1)]);
  return [WALK.home[id], ...WALK.way[id].map(at), ...(to === "moon" ? [at("neo"), at("door")] : []), end];
}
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
/** 걷는 냥이 하나. o = { id, x, y, left, up, far: 걸은 거리, lift: 뛰어오른 높이 }. 네 장이면 1234, 두 장이면 번갈아 */
export function drawCat(g, sheet, o) {
  const set = WALK.cats[o.id][o.up ? "back" : "front"], z = WALK.scale, step = o.far / 26, [ax, ay, w, h, mid] = set[Math.floor(step) % set.length], bob = Math.abs(Math.sin(step * Math.PI / 2)) * 2.5 + (o.lift ?? 0);
  g.save(); g.translate(o.x, o.y);
  g.fillStyle = "rgba(40,30,70,.2)"; g.beginPath(); g.ellipse(0, -4, 46, 14, 0, 0, TAU); g.fill();
  if (o.left) g.scale(-1, 1);
  g.drawImage(sheet, ax, ay, w, h, -mid, 3 - h / z - bob, w / z, h / z);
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
  const [x, y] = WALK.neo.book, r = 176;
  g.save();
  glow.forEach((c, i) => { g.globalAlpha = a * (.62 + .2 * Math.sin(t * 1.6 + i * Math.PI)); g.drawImage(c, x - r, y - r, r * 2, r * 2); });
  g.restore();
}
/** 책 위로 떠오르는 별자리: 몸보다 나중에 그린다. n은 이어진 별의 수(기록이 쌓일수록 늘린다) */
const SKY = [[1652, 934], [1670, 905], [1650, 884], [1666, 846], [1697, 822], null, [1880, 938], [1862, 912], [1880, 882], [1858, 858], [1872, 832]];
export function drawSky(g, t, n) {
  g.save(); g.lineCap = "round";
  const some = SKY.filter((p, i) => !p || i < 5 ? i < n || !p : i - 6 < n);
  for (const [w, c] of [[6, "rgba(190,160,255,.5)"], [2, "#fffdf0"]]) { g.lineWidth = w; g.strokeStyle = c; g.beginPath(); let pen = false; for (const p of some) { if (!p) { pen = false; continue; } g[pen ? "lineTo" : "moveTo"](...p); pen = true; } g.stroke(); }
  some.forEach((p, i) => { if (!p) return; const r = 8.5 + Math.sin(t * 2 + i * 1.9) * 1.8; g.beginPath(); for (let k = 0; k < 8; k++) { const q = k & 1 ? r * .36 : r, e = k * Math.PI / 4; g.lineTo(p[0] + Math.sin(e) * q, p[1] - Math.cos(e) * q); } g.closePath(); g.fillStyle = "#fffdf0"; g.fill(); g.lineWidth = 1.8; g.strokeStyle = "#9b7be0"; g.stroke(); });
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
