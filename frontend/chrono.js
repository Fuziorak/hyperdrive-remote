// Chronomètre manuel (Départ / Tour / Fin / Reset). Toujours manuel : pas de détection de tour.

import { state } from "./state.js";
import { $, formatMs, toast } from "./ui.js";

const c = state.chrono;

export function updateChronoUI() {
  const now = performance.now();
  const total = c.running ? now - c.startTs : c.frozenTotal;
  const lap = c.running ? now - c.lapStartTs : c.frozenLap;
  $("raceTimer").textContent = formatMs(total);
  $("raceLapCurrent").textContent = c.running || c.laps.length ? formatMs(lap) : "—";
  $("raceBest").textContent = formatMs(c.bestMs);
  $("raceLapCount").textContent = String(c.laps.length);
  $("raceLapList").innerHTML = c.laps
    .map((ms, i) => `<div class="lap-row${ms === c.bestMs ? " best" : ""}"><span>Tour ${i + 1}</span><strong>${formatMs(ms)}</strong></div>`)
    .join("");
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
  c.laps.push(lapMs);
  if (c.bestMs == null || lapMs < c.bestMs) c.bestMs = lapMs;
  c.lapStartTs = now;
  updateChronoUI();
  toast(`Tour ${c.laps.length}: ${formatMs(lapMs)}`);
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
