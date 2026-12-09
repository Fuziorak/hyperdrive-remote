// Conduite clavier : W/S vitesse, A/D voie (maintenus), Espace = défauts, 1/2 = piste.

import {
  cockpitEl, sendLane, sendSpeed, setCockpitLaneUI, setCockpitSpeedUI, setPilotFocus, updateFleetCount,
} from "./cockpit.js";
import { state } from "./state.js";
import { $, clamp, toast, toastError } from "./ui.js";

const MANUAL_DEFAULTS = { velocity: 700, lane: 0, acceleration: 1400 };
const SPEED_STEP = 40;
const LANE_STEP = 8;
const REPEAT_MS = 200;

const heldKeys = new Set();
const repeatTimers = {};
const busy = {};

function activeManualSlot() {
  if (state.manualSlot === "B" && state.slots.B) return "B";
  if (state.slots.A) return "A";
  if (state.slots.B) return "B";
  return null;
}

function stopRepeat(code) {
  heldKeys.delete(code);
  clearInterval(repeatTimers[code]);
  delete repeatTimers[code];
  delete busy[code];
}

function stopAllRepeats() {
  [...heldKeys].forEach(stopRepeat);
}

/** Répète l'action toutes les REPEAT_MS tant que la touche est maintenue (sans empiler les requêtes). */
function startRepeat(code, action) {
  if (heldKeys.has(code)) return;
  heldKeys.add(code);
  const tick = () => {
    if (busy[code]) return;
    busy[code] = true;
    Promise.resolve()
      .then(action)
      .catch(toastError)
      .finally(() => { busy[code] = false; });
  };
  tick();
  repeatTimers[code] = setInterval(tick, REPEAT_MS);
}

function setManualDrive(on) {
  state.manualDrive = !!on;
  if (!state.manualDrive) stopAllRepeats();
  const btn = $("btnManualDrive");
  btn.setAttribute("aria-pressed", state.manualDrive ? "true" : "false");
  btn.textContent = state.manualDrive ? "Clavier ON" : "Clavier WASD";
  $("manualDriveHint").hidden = !state.manualDrive;
  if (state.manualDrive) {
    state.manualSlot = state.slots[state.pilotSlot]
      ? state.pilotSlot
      : state.slots.A ? "A" : state.slots.B ? "B" : "A";
    toast(`WASD maintenu → piste ${state.manualSlot}`);
  } else {
    toast("Clavier OFF");
  }
}

function slotOrWarn() {
  const slot = activeManualSlot();
  if (!slot) {
    toast("Assigne un véhicule d’abord");
    stopAllRepeats();
  }
  return slot;
}

async function adjust(sliderSel, setUI, send, delta) {
  const slot = slotOrWarn();
  if (!slot) return;
  const slider = cockpitEl(slot).querySelector(sliderSel);
  setUI(slot, clamp(Number(slider.value) + delta, Number(slider.min), Number(slider.max)));
  await send(slot, { quiet: true });
}

const adjustSpeed = (delta) => adjust(".speed-slider", setCockpitSpeedUI, sendSpeed, delta);
const adjustLane = (delta) => adjust(".lane-slider", setCockpitLaneUI, sendLane, delta);

async function resetDefaults() {
  const slot = slotOrWarn();
  if (!slot) return;
  setCockpitSpeedUI(slot, MANUAL_DEFAULTS.velocity);
  setCockpitLaneUI(slot, MANUAL_DEFAULTS.lane);
  cockpitEl(slot).querySelector(".accel-input").value = String(MANUAL_DEFAULTS.acceleration);
  await sendSpeed(slot, { quiet: true });
  await sendLane(slot, { quiet: true });
  toast(`Défauts piste ${slot}: ${MANUAL_DEFAULTS.velocity} mm/s · offset 0`);
}

function isTypingTarget(el) {
  if (!el) return false;
  const tag = (el.tagName || "").toLowerCase();
  return tag === "input" || tag === "textarea" || tag === "select" || el.isContentEditable;
}

function keyCode(ev) {
  if (ev.code === "Space") return "space";
  const k = ev.key.length === 1 ? ev.key.toLowerCase() : "";
  return ["w", "a", "s", "d", "1", "2"].includes(k) ? k : null;
}

const REPEAT_ACTIONS = {
  w: () => adjustSpeed(SPEED_STEP),
  s: () => adjustSpeed(-SPEED_STEP),
  a: () => adjustLane(-LANE_STEP),
  d: () => adjustLane(LANE_STEP),
};

export function wireKeyboard() {
  $("btnManualDrive").addEventListener("click", () => setManualDrive(!state.manualDrive));

  document.addEventListener("keydown", (ev) => {
    if (!state.manualDrive || isTypingTarget(ev.target)) return;
    const code = keyCode(ev);
    if (!code) return;
    ev.preventDefault();
    if (code === "1" || code === "2") {
      state.manualSlot = code === "1" ? "A" : "B";
      setPilotFocus(state.manualSlot); // le cockpit affiché suit la piste clavier
      updateFleetCount();
      toast(`Clavier → piste ${state.manualSlot}`);
      return;
    }
    if (ev.repeat) return; // notre intervalle gère le maintien, on ignore l'auto-repeat OS
    if (code === "space") {
      resetDefaults().catch(toastError);
      return;
    }
    startRepeat(code, REPEAT_ACTIONS[code]);
  });

  document.addEventListener("keyup", (ev) => {
    if (!state.manualDrive) return;
    const code = keyCode(ev);
    if (code && REPEAT_ACTIONS[code]) stopRepeat(code);
  });

  window.addEventListener("blur", stopAllRepeats);
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) stopAllRepeats();
  });
}
