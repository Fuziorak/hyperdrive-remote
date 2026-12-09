// Chronomètre manuel (Départ / Tour / Fin / Reset). Toujours manuel : pas de détection de tour.
// Les valeurs sont aussi recopiées dans tous les éléments [data-chrono="timer|lap|best|count|delta|live"]
// (mini-chrono de la vue Pilotage, etc.) ; l'historique des tours affiche l'écart au meilleur tour précédent.

import { state } from "./state.js";
import { $, formatMs, toast } from "./ui.js";

const c = state.chrono;

/** Écart signé en secondes : "+0.34" / "−0.12". */
export function formatDelta(ms) {
  if (ms == null || Number.isNaN(ms)) return "—";
  const s = Math.abs(ms) / 1000;
  if (s < 0.005) return "±0.00";
  return `${ms > 0 ? "+" : "−"}${s.toFixed(2)}`;
}

function mirror(key, text, tone = null) {
  document.querySelectorAll(`[data-chrono="${key}"]`).forEach((el) => {
    el.textContent = text;
    el.classList.toggle("is-ahead", tone === "ahead");
    el.classList.toggle("is-behind", tone === "behind");
  });
}

const toneOf = (ms) => (ms == null || Math.abs(ms) < 5 ? null : ms < 0 ? "ahead" : "behind");

/** Écart de chaque tour par rapport au meilleur des tours précédents (null pour le 1er). */
function lapDeltas() {
  let best = null;
  return c.laps.map((ms) => {
    const d = best == null ? null : ms - best;
    if (best == null || ms < best) best = ms;
    return d;
  });
}

function renderLapHistory() {
  const deltas = lapDeltas();
  const maxAbs = Math.max(1, ...deltas.map((d) => (d == null ? 0 : Math.abs(d))));
  // Plus récent en premier
  $("raceLapList").innerHTML = c.laps
    .map((ms, i) => {
      const d = deltas[i];
      const tone = toneOf(d);
      const w = d == null ? 0 : Math.round((Math.abs(d) / maxAbs) * 100);
      const label = d == null ? "réf." : formatDelta(d);
      return `<div class="lap-row${ms === c.bestMs ? " best" : ""}">
        <span>T${i + 1}</span><strong>${formatMs(ms)}</strong>
        <span class="lap-delta ${tone || ""}">${label}</span>
        <i class="lap-bar ${tone === "ahead" ? "ahead" : ""}" style="--w:${w}%"></i>
      </div>`;
    })
    .reverse()
    .join("");
}

export function updateChronoUI() {
  const now = performance.now();
  const total = c.running ? now - c.startTs : c.frozenTotal;
  const lap = c.running ? now - c.lapStartTs : c.frozenLap;
  const hasLap = c.running || c.laps.length;

  const timerTxt = formatMs(total);
  const lapTxt = hasLap ? formatMs(lap) : "—";
  const bestTxt = formatMs(c.bestMs);
  $("raceTimer").textContent = timerTxt;
  $("raceLapCurrent").textContent = lapTxt;
  $("raceBest").textContent = bestTxt;
  $("raceLapCount").textContent = String(c.laps.length);

  // Écart du dernier tour vs meilleur précédent ; écart live vs meilleur tour
  const deltas = lapDeltas();
  const lastDelta = deltas.length ? deltas[deltas.length - 1] : null;
  const live = c.running && c.bestMs != null ? lap - c.bestMs : null;

  mirror("timer", timerTxt);
  mirror("lap", lapTxt);
  mirror("best", bestTxt);
  mirror("count", String(c.laps.length));
  mirror("delta", formatDelta(lastDelta), toneOf(lastDelta));
  mirror("live", formatDelta(live), toneOf(live));

  // Liste reconstruite seulement quand les tours changent (évite de la réécrire à chaque frame)
  const sig = `${c.laps.length}:${c.bestMs}`;
  if (c._renderedSig !== sig) {
    c._renderedSig = sig;
    renderLapHistory();
  }
}

function tick() {
  if (!c.running) return;
  updateChronoUI();
  c.raf = requestAnimationFrame(tick);
}

function start() {
  const now = performance.now();
  Object.assign(c, { running: true, startTs: now, lapStartTs: now, frozenTotal: 0, frozenLap: 0 });
  cancelAnimationFrame(c.raf);
  c.raf = requestAnimationFrame(tick);
  toast("Départ !");
}

function lap() {
  if (!c.running) {
    toast("Lance le chrono d'abord");
    return;
  }
  const now = performance.now();
  const lapMs = now - c.lapStartTs;
  const prevBest = c.bestMs;
  c.laps.push(lapMs);
  if (c.bestMs == null || lapMs < c.bestMs) c.bestMs = lapMs;
  c.lapStartTs = now;
  updateChronoUI();
  toast(
    prevBest == null
      ? `Tour ${c.laps.length}: ${formatMs(lapMs)}`
      : `Tour ${c.laps.length}: ${formatMs(lapMs)} (${formatDelta(lapMs - prevBest)})`
  );
}

export function stopChrono() {
  if (!c.running) return;
  const now = performance.now();
  c.frozenTotal = now - c.startTs;
  c.frozenLap = now - c.lapStartTs;
  c.running = false;
  cancelAnimationFrame(c.raf);
  updateChronoUI();
}

function reset() {
  cancelAnimationFrame(c.raf);
  Object.assign(c, {
    running: false, startTs: 0, lapStartTs: 0, bestMs: null, laps: [], frozenTotal: 0, frozenLap: 0,
    _renderedSig: null,
  });
  updateChronoUI();
}

export function wireChrono() {
  $("btnRaceStart").addEventListener("click", start);
  $("btnRaceLap").addEventListener("click", lap);
  $("btnRaceStop").addEventListener("click", stopChrono);
  $("btnRaceReset").addEventListener("click", reset);
  updateChronoUI();
}
