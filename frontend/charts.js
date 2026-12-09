// Mini-graphiques canvas (sans dépendance) : historique de vitesse + profil de vitesse du circuit.
// Données réelles uniquement : aucune valeur simulée, les trous restent des trous.

const COLORS = {
  grid: "rgba(148, 163, 184, 0.14)",
  axis: "#64748b",
  measured: "#2DD4BF",
  cmd: "#FFB020",
  straight: "#4B9EFF",
  preturn: "#FFB020",
  turn: "#FF405B",
  current: "#2DD4BF",
  text: "#94A3B8",
};
const MONO = '10px "JetBrains Mono", "Cascadia Mono", Consolas, monospace';

/** Prépare le canvas (HiDPI). Retourne null si invisible (vue masquée). */
function prepare(canvas) {
  if (!canvas) return null;
  const rect = canvas.getBoundingClientRect();
  const w = Math.round(rect.width);
  const h = Math.round(rect.height);
  if (w < 8 || h < 8) return null;
  const dpr = window.devicePixelRatio || 1;
  if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {
    canvas.width = Math.round(w * dpr);
    canvas.height = Math.round(h * dpr);
  }
  const ctx = canvas.getContext("2d");
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, w, h);
  return { ctx, w, h };
}

// ——— historique de vitesse ———

/** Tampon glissant d'échantillons { t, m (mesurée|null), c (demandée|null) }. */
export class SeriesBuffer {
  constructor(windowMs = 90000) {
    this.windowMs = windowMs;
    this.samples = [];
  }

  push(measured, commanded) {
    const t = Date.now();
    this.samples.push({
      t,
      m: Number.isFinite(measured) ? measured : null,
      c: Number.isFinite(commanded) ? commanded : null,
    });
    const min = t - this.windowMs - 2000;
    while (this.samples.length && this.samples[0].t < min) this.samples.shift();
  }
}

function strokeSeries(ctx, pts, color, { width = 1.8, dash = null, fill = null, baseY = 0 } = {}) {
  // pts : [[x, y] | null] — null coupe la ligne (donnée manquante)
  let run = [];
  const runs = [];
  pts.forEach((p) => {
    if (p) run.push(p);
    else if (run.length) { runs.push(run); run = []; }
  });
  if (run.length) runs.push(run);

  runs.forEach((r) => {
    if (fill && r.length > 1) {
      ctx.beginPath();
      ctx.moveTo(r[0][0], baseY);
      r.forEach(([x, y]) => ctx.lineTo(x, y));
      ctx.lineTo(r[r.length - 1][0], baseY);
      ctx.closePath();
      ctx.fillStyle = fill;
      ctx.fill();
    }
    ctx.beginPath();
    r.forEach(([x, y], i) => (i ? ctx.lineTo(x, y) : ctx.moveTo(x, y)));
    ctx.lineWidth = width;
    ctx.strokeStyle = color;
    ctx.setLineDash(dash || []);
    ctx.lineJoin = "round";
    ctx.stroke();
    ctx.setLineDash([]);
  });
}

/** Courbe vitesse mesurée (aire) + vitesse demandée (pointillé) sur la fenêtre glissante. */
export function drawSpeedHistory(canvas, buffer, { max = 1000 } = {}) {
  const p = prepare(canvas);
  if (!p) return;
  const { ctx, w, h } = p;
  const padL = 30;
  const padR = 6;
  const padT = 6;
  const padB = 14;
  const plotW = w - padL - padR;
  const plotH = h - padT - padB;
  const now = Date.now();
  const win = buffer.windowMs;

  const peak = buffer.samples.reduce((a, s) => Math.max(a, s.m ?? 0, s.c ?? 0), 0);
  const top = Math.max(max, Math.ceil(peak / 250) * 250);
  const X = (t) => padL + ((t - (now - win)) / win) * plotW;
  const Y = (v) => padT + plotH - (Math.max(0, Math.min(top, v)) / top) * plotH;

  ctx.font = MONO;
  ctx.fillStyle = COLORS.axis;
  ctx.textBaseline = "middle";
  ctx.textAlign = "right";
  ctx.lineWidth = 1;
  for (let i = 0; i <= 4; i += 1) {
    const v = (top / 4) * i;
    const y = Math.round(Y(v)) + 0.5;
    ctx.strokeStyle = COLORS.grid;
    ctx.beginPath();
    ctx.moveTo(padL, y);
    ctx.lineTo(w - padR, y);
    ctx.stroke();
    ctx.fillText(String(Math.round(v)), padL - 4, y);
  }
  ctx.textAlign = "center";
  ctx.textBaseline = "alphabetic";
  [0, 30, 60, 90].forEach((s) => {
    if (s * 1000 > win) return;
    ctx.fillText(s === 0 ? "now" : `-${s}s`, Math.min(w - 14, Math.max(padL + 6, X(now - s * 1000))), h - 2);
  });

  if (!buffer.samples.length) {
    ctx.fillStyle = COLORS.text;
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.fillText("en attente de données…", padL + plotW / 2, padT + plotH / 2);
    return;
  }

  const grad = ctx.createLinearGradient(0, padT, 0, padT + plotH);
  grad.addColorStop(0, "rgba(45, 212, 191, 0.28)");
  grad.addColorStop(1, "rgba(45, 212, 191, 0)");
  const cmdPts = buffer.samples.map((s) => (s.c == null ? null : [X(s.t), Y(s.c)]));
  const mPts = buffer.samples.map((s) => (s.m == null ? null : [X(s.t), Y(s.m)]));
  strokeSeries(ctx, cmdPts, COLORS.cmd, { width: 1.3, dash: [4, 3] });
  strokeSeries(ctx, mPts, COLORS.measured, { width: 1.9, fill: grad, baseY: padT + plotH });
}

// ——— profil de vitesse du circuit ———

const KIND_COLOR = { straight: COLORS.straight, preturn: COLORS.preturn, turn: COLORS.turn };

/**
 * Barres par segment (hauteur = vitesse cible du profil de course).
 * profile : [{ index, kind, speed }] ; current / start : index de segment.
 * Retourne { min, max, count } pour l'affichage méta, ou null si rien à dessiner.
 */
export function drawSpeedProfile(canvas, profile, { current = null, start = null, vmax = 1000 } = {}) {
  const p = prepare(canvas);
  const n = profile?.length || 0;
  if (!p) return n ? summarize(profile) : null;
  const { ctx, w, h } = p;
  const padL = 30;
  const padR = 4;
  const padT = 6;
  const padB = 14;
  const plotW = w - padL - padR;
  const plotH = h - padT - padB;

  ctx.font = MONO;
  ctx.textAlign = "right";
  ctx.textBaseline = "middle";
  ctx.lineWidth = 1;
  [0, 0.5, 1].forEach((f) => {
    const y = Math.round(padT + plotH - f * plotH) + 0.5;
    ctx.strokeStyle = COLORS.grid;
    ctx.beginPath();
    ctx.moveTo(padL, y);
    ctx.lineTo(w - padR, y);
    ctx.stroke();
    ctx.fillStyle = COLORS.axis;
    ctx.fillText(String(Math.round(vmax * f)), padL - 4, y);
  });

  if (!n) {
    ctx.fillStyle = COLORS.text;
    ctx.textAlign = "center";
    ctx.fillText("pas de profil — charge une map", padL + plotW / 2, padT + plotH / 2);
    return null;
  }

  const slot = plotW / n;
  const bw = Math.max(1, slot - (slot > 5 ? 1.5 : 0.5));
  profile.forEach((seg, i) => {
    const speed = Math.max(0, Math.min(vmax, Number(seg.speed) || 0));
    const bh = Math.max(1, (speed / vmax) * plotH);
    const x = padL + i * slot;
    const y = padT + plotH - bh;
    ctx.fillStyle = KIND_COLOR[seg.kind] || COLORS.straight;
    ctx.globalAlpha = i === current ? 1 : 0.62;
    ctx.fillRect(x, y, bw, bh);
  });
  ctx.globalAlpha = 1;

  if (current != null && current >= 0 && current < n) {
    const x = padL + current * slot + bw / 2;
    ctx.strokeStyle = COLORS.current;
    ctx.lineWidth = 1.5;
    ctx.beginPath();
    ctx.moveTo(x, padT);
    ctx.lineTo(x, padT + plotH + 3);
    ctx.stroke();
    ctx.fillStyle = COLORS.current;
    ctx.beginPath();
    ctx.moveTo(x - 3.5, padT + plotH + 8);
    ctx.lineTo(x + 3.5, padT + plotH + 8);
    ctx.lineTo(x, padT + plotH + 2);
    ctx.closePath();
    ctx.fill();
  }
  if (start != null && start >= 0 && start < n) {
    ctx.fillStyle = "#FF405B";
    ctx.fillRect(padL + start * slot, padT + plotH + 9, Math.max(2, bw), 3);
  }
  return summarize(profile);
}

function summarize(profile) {
  const speeds = profile.map((s) => Number(s.speed) || 0);
  return { min: Math.min(...speeds), max: Math.max(...speeds), count: profile.length };
}
