// Pistes A/B : garage, cockpits (vitesse, voie, feux, Hold), profils,
// jauge SVG + télémétrie latérale, sélecteur double de véhicule, focus de pilotage.

import { post, vehiclePost } from "./api.js";
import { SeriesBuffer, drawSpeedHistory } from "./charts.js";
import { applySnapshot } from "./connection.js";
import {
  BUILTIN_PROFILES, LIGHT_PRESET_BTNS, SLOTS, SLOTS_KEY, STORAGE_KEY, state,
} from "./state.js";
import {
  $, clamp, escapeHtml, isUserEditing, logLine, pushEvent, setText, toast, toastError,
} from "./ui.js";

export function cockpitEl(slot) {
  return document.querySelector(`.cockpit[data-slot="${slot}"]`);
}

// ——— jauge / visuels télémétrie ———

const GAUGE_MAX = 1000;
const LANE_MIN = -68;
const LANE_MAX = 68;
const LANE_QUICK = [-68, -34, 0, 34, 68];

/** Historique des vitesses (mesurée / demandée) par piste, échantillonné toutes les 500 ms. */
const speedBuffers = { A: new SeriesBuffer(90000), B: new SeriesBuffer(90000) };
let samplerTimer = null;

/** Jauge : arc = vitesse mesurée réelle (mm/s). */
function updateGauge(root, v) {
  const gauge = root.querySelector(".gauge");
  if (!gauge) return;
  const measured = v && v.speed != null ? Number(v.speed) : null;
  const frac = measured == null || Number.isNaN(measured) ? 0 : clamp(measured / GAUGE_MAX, 0, 1);
  root.querySelector(".gauge-fill")?.setAttribute("stroke-dasharray", `${(frac * 100).toFixed(1)} 100`);
  gauge.dataset.zone = frac > 0.8 ? "high" : frac > 0.5 ? "mid" : "low";
}

/** Repère orange de la jauge = vitesse demandée (slider). */
function updateGaugeCmd(root) {
  if (!root) return;
  const cmd = Number(root.querySelector(".speed-slider").value) || 0;
  const frac = clamp(cmd / GAUGE_MAX, 0, 1);
  root.querySelector(".gauge-cmd-mark")?.setAttribute("transform", `rotate(${(-120 + 240 * frac).toFixed(1)} 100 100)`);
  const txt = root.querySelector(".gauge-cmd-text");
  if (txt) txt.textContent = String(cmd);
}

function updateBatteryRssi(root, v) {
  const fill = root.querySelector(".bat-fill");
  if (fill) {
    const lvl = v.batteryLevel;
    fill.style.width = lvl != null ? `${clamp(Number(lvl), 0, 100)}%` : "0%";
    fill.dataset.level = lvl == null ? "" : lvl > 50 ? "ok" : lvl > 20 ? "mid" : "low";
  }
  const bars = root.querySelectorAll(".rssi-bars i");
  const r = v.rssi != null ? Number(v.rssi) : null;
  // dBm : plus proche de 0 = meilleur signal
  const n = r == null || Number.isNaN(r) ? 0 : r >= -55 ? 4 : r >= -67 ? 3 : r >= -78 ? 2 : r >= -90 ? 1 : 0;
  bars.forEach((b, i) => b.classList.toggle("on", i < n));
}

/** Position du marqueur de voie + bouton rapide actif. */
function updateLaneVisual(root) {
  if (!root) return;
  const val = Number(root.querySelector(".lane-slider").value) || 0;
  const pct = ((clamp(val, LANE_MIN, LANE_MAX) - LANE_MIN) / (LANE_MAX - LANE_MIN)) * 100;
  root.querySelector(".lane-meter")?.style.setProperty("--lane", `${pct.toFixed(1)}%`);
  root.querySelectorAll(".lane-quick .btn").forEach((b) => {
    b.classList.toggle("is-active", Number(b.dataset.lane) === val);
  });
}

// ——— sélecteur double véhicule + focus pilotage ———

function updateSelectorCard(slot) {
  const card = document.querySelector(`.veh-sel[data-slot="${slot}"]`);
  if (!card) return;
  const id = state.slots[slot];
  const v = (id && state.vehicles[id]) || null;
  card.querySelector(".veh-sel-model").textContent = v ? v.model || "Véhicule" : "Libre";
  card.querySelector(".veh-sel-meta").textContent = id
    ? `${id}${v && v.connected && v.speed != null ? ` · ${v.speed} mm/s` : ""}`
    : "Aucun véhicule";
  card.classList.toggle("is-empty", !id);
  const stateEl = card.querySelector(".veh-sel-state");
  if (stateEl) stateEl.dataset.conn = v && v.connected ? "on" : "off";
}

/** Affiche la piste A, B, ou les deux (dual) dans Pilotage. */
export function setPilotFocus(slot) {
  const dual = slot === "dual";
  if (!dual && !SLOTS.includes(slot)) return;
  state.pilotSlot = dual ? "dual" : slot;
  if (!dual) {
    state.manualSlot = slot; // WASD suit la piste affichée (en dual : inchangé / 1-2)
    const id = state.slots[slot];
    if (id) state.selectedId = id;
  }
  $("viewPilot")?.setAttribute("data-focus", dual ? "dual" : slot);
  document.querySelectorAll(".cockpit").forEach((el) => {
    el.classList.toggle("is-focused", dual || el.dataset.slot === slot);
  });
  document.querySelectorAll(".veh-sel").forEach((el) => {
    const on = el.dataset.slot === (dual ? "dual" : slot);
    el.classList.toggle("is-active", on);
    el.setAttribute("aria-selected", on ? "true" : "false");
  });
  updateFleetCount();
  updateHero();
  redrawSpeedHistory();
}

export function redrawSpeedHistory() {
  SLOTS.forEach((slot) => {
    const canvas = cockpitEl(slot)?.querySelector(".speed-history");
    if (canvas) drawSpeedHistory(canvas, speedBuffers[slot]);
  });
}

function startSpeedSampler() {
  if (samplerTimer) return;
  samplerTimer = setInterval(() => {
    SLOTS.forEach((slot) => {
      const root = cockpitEl(slot);
      const id = state.slots[slot];
      const v = (id && state.vehicles[id]) || null;
      const live = !!(root && v && v.connected);
      speedBuffers[slot].push(
        live && v.speed != null ? Number(v.speed) : null,
        live ? Number(root.querySelector(".speed-slider").value) : null
      );
    });
    redrawSpeedHistory();
  }, 500);
  window.addEventListener("resize", redrawSpeedHistory);
}

/** Id du véhicule de la piste, sinon toast + throw "no vehicle". */
export function requireSlot(slot) {
  const id = state.slots[slot];
  if (!id) {
    toast(`Piste ${slot} vide`);
    throw new Error("no vehicle");
  }
  return id;
}

export function assignedIds() {
  return SLOTS.map((s) => state.slots[s]).filter(Boolean);
}

// ——— persistance locale (slots + profils) ———

function saveSlots() {
  localStorage.setItem(SLOTS_KEY, JSON.stringify(state.slots));
}

export function loadSlots() {
  try {
    const raw = JSON.parse(localStorage.getItem(SLOTS_KEY) || "{}");
    // Ignore les anciens ids de simulation
    const isFake = (id) => /^SIM/i.test(String(id || ""));
    SLOTS.forEach((s) => {
      if (raw[s] && !isFake(raw[s])) state.slots[s] = raw[s];
    });
    if (SLOTS.some((s) => isFake(raw[s]))) saveSlots();
  } catch {
    /* ignore */
  }
}

function loadCustomProfiles() {
  try {
    return JSON.parse(localStorage.getItem(STORAGE_KEY) || "[]");
  } catch {
    return [];
  }
}

function saveCustomProfiles(list) {
  localStorage.setItem(STORAGE_KEY, JSON.stringify(list));
}

// ——— affichage cockpit ———

function cockpitMode(slot) {
  const id = state.slots[slot];
  if (!id) return "idle";
  const t = state.track;
  const same = (other) => (other || "").toUpperCase() === id.toUpperCase();
  if (t.raceActive && same(t.raceVehicle)) return "race";
  if (t.mapping && same(t.mappingVehicle)) return "mapping";
  const spd = Number(cockpitEl(slot)?.querySelector(".speed-slider")?.value || 0);
  return spd <= 0 ? "stop" : "manual";
}

const MODE_LABELS = { idle: "Libre", manual: "Manuel", mapping: "Mapping", race: "Course", stop: "Arrêt" };

export function updateCockpitChrome(slot) {
  const root = cockpitEl(slot);
  if (!root) return;
  const id = state.slots[slot];
  const v = (id && state.vehicles[id]) || null;
  const q = (sel) => root.querySelector(sel);

  const mode = cockpitMode(slot);
  const modeEl = q(".mode-badge");
  modeEl.dataset.mode = mode;
  modeEl.textContent = MODE_LABELS[mode] || mode;

  const connEl = q(".conn-badge");
  const on = !!(v && v.connected);
  connEl.dataset.conn = on ? "on" : "off";
  connEl.textContent = on ? "Connecté" : v ? "Hors ligne" : "Vide";

  q(".t-cmd-speed").textContent = q(".speed-value").textContent || "0";
  q(".t-light-preset").textContent = state.lightPreset[slot] || "—";
  updateGaugeCmd(root);
  updateSelectorCard(slot);

  q(".hold-bar").classList.toggle("is-active", !!(id && state.hold[id]));
  const stats = (id && state.holdStats[id]) || {};
  q(".hold-hz-label").textContent = `${state.holdHz} Hz`;
  q(".hold-sent-label").textContent = `${stats.sent || 0} envois`;
  q(".hold-last-label").textContent = stats.lastSentAt
    ? `dernier : ${new Date(stats.lastSentAt * 1000).toLocaleTimeString()}`
    : "dernier : —";

  const banner = q(".conflict-banner");
  const conflict = id && state.conflicts[id];
  if (conflict && Date.now() / 1000 - (conflict.ts || 0) < 4) {
    banner.hidden = false;
    q(".conflict-detail").textContent =
      `${conflict.command} local=${conflict.localValue} ≠ ext=${conflict.foreignValue}` +
      ` · caller ${conflict.foreignCallerId}${conflict.holdActive ? " · Hold ON" : ""}`;
  } else {
    banner.hidden = true;
  }
}

export function refreshAllCockpitChrome() {
  SLOTS.forEach(updateCockpitChrome);
}

export function updateFleetCount() {
  const ids = Object.keys(state.vehicles || {});
  const conn = ids.filter((id) => state.vehicles[id]?.connected).length;
  setText("fleetCountLabel", `${ids.length} détectés · ${conn} conn.`);
  setText("kbFocusLabel", state.manualSlot || "A");
}

export function updateTelemetry(slot) {
  const root = cockpitEl(slot);
  const id = state.slots[slot];
  const v = (id && state.vehicles[id]) || {};
  const set = (sel, text) => { root.querySelector(sel).textContent = text; };
  set(".t-status", v.status || (v.connected ? "connected" : "—"));
  set(".t-battery", v.batteryLevel != null ? `${v.batteryLevel}%` : "—");
  set(".t-speed", v.speed != null ? String(v.speed) : "—");
  set(".t-track", v.onTrack == null ? "—" : v.onTrack ? "oui" : "non");
  root.querySelector(".t-track").dataset.on = v.onTrack == null ? "" : v.onTrack ? "1" : "0";
  set(".t-rssi", v.rssi != null ? String(v.rssi) : "—");
  const wd = v.wheelDistance;
  set(".t-wheels", wd ? `${wd.left} / ${wd.right}` : "—");
  updateGauge(root, v);
  updateBatteryRssi(root, v);
  updateSelectorCard(slot);
}

/** Télémétrie des pistes où roule ce véhicule. */
export function updateTelemetryFor(vehicleId) {
  SLOTS.forEach((s) => {
    if (state.slots[s] === vehicleId) updateTelemetry(s);
  });
}

export function refreshCockpit(slot) {
  const root = cockpitEl(slot);
  if (!root) return;
  const id = state.slots[slot];
  const v = (id && state.vehicles[id]) || null;
  root.querySelector(".cockpit-title").textContent = v ? v.model || "Véhicule" : "Libre";
  root.querySelector(".cockpit-id").textContent = id
    ? `${id}${v && v.connected ? " · prêt" : " · connexion…"}`
    : slot === "A"
      ? "Assigne un véhicule (Config → Garage)"
      : "2e véhicule → piste B";
  root.classList.toggle("empty-slot", !id);
  root.querySelector(".hold-toggle-input").checked = !!(id && state.hold[id]);
  updateTelemetry(slot);
  updateCockpitChrome(slot);
  if (slot === "A") updateHero();
  updateFleetCount();
}

export function refreshAllCockpits() {
  SLOTS.forEach(refreshCockpit);
}

export function updateHero() {
  const hero = $("selectedHero");
  const title = $("heroTitle");
  const meta = $("heroMeta");
  if (!hero || !title || !meta) return;
  const id = state.selectedId || state.slots.A;
  const v = (id && state.vehicles[id]) || null;
  if (!v) {
    title.textContent = "Aucun";
    meta.textContent = "Garage → piste A/B";
    hero.classList.remove("active");
    return;
  }
  title.textContent = v.model || "Véhicule";
  meta.textContent = [
    id,
    v.connected ? "connecté" : v.status || "détecté",
    v.batteryLevel != null ? `${v.batteryLevel}%` : null,
    v.speed != null ? `${v.speed} mm/s` : null,
  ]
    .filter(Boolean)
    .join(" · ");
  // Relance l'animation d'apparition
  hero.classList.remove("active");
  void hero.offsetWidth;
  hero.classList.add("active");
}

// ——— garage / affectation des pistes ———

function assignSlot(slot, vehicleId) {
  SLOTS.forEach((s) => {
    if (state.slots[s] === vehicleId) state.slots[s] = null;
  });
  state.slots[slot] = vehicleId;
  state.selectedId = vehicleId;
  saveSlots();
  renderVehicles();
  refreshAllCockpits();
  setPilotFocus(slot);
}

function clearSlot(slot) {
  if (state.slots[slot] && state.selectedId === state.slots[slot]) {
    state.selectedId = state.slots.A || state.slots.B || null;
  }
  state.slots[slot] = null;
  saveSlots();
  renderVehicles();
  refreshAllCockpits();
}

function pickSlotForVehicle(vehicleId) {
  const current = SLOTS.find((s) => state.slots[s] === vehicleId);
  if (current) return current;
  // Première piste libre ; si les deux sont prises, un 3e véhicule remplace la piste A.
  return SLOTS.find((s) => !state.slots[s]) || "A";
}

export async function selectVehicleForControl(vehicleId, preferredSlot) {
  const slot = preferredSlot || pickSlotForVehicle(vehicleId);
  assignSlot(slot, vehicleId);
  try {
    await vehiclePost(vehicleId, "connect", { enable: true });
    toast(`Piste ${slot} · connecté — voir Pilotage`);
  } catch (err) {
    toast(err.message);
  }
}

export function rememberGarageOrder(id) {
  if (id && !state.garageOrder.includes(id)) state.garageOrder.push(id);
}

function vehicleRowClass(id) {
  const onA = state.slots.A === id;
  const onB = state.slots.B === id;
  const selected = state.selectedId === id || onA;
  return `vehicle-item${onA || onB ? " active" : ""}${selected ? " selected-control" : ""}`;
}

function vehicleRowSubtitle(id) {
  const v = state.vehicles[id] || {};
  const slotLabel = state.slots.A === id ? " · piste A" : state.slots.B === id ? " · piste B" : "";
  return `${id}${slotLabel}${v.connected ? "" : " · à connecter"}`;
}

function vehicleBadge(v) {
  return { cls: `badge ${v.connected ? "on" : ""}`, text: v.connected ? "connecté" : v.status || "vu" };
}

export function renderVehicles() {
  const list = $("vehicleList");
  // Ordre de première apparition, stable (jamais retrié sur la télémétrie)
  Object.keys(state.vehicles).forEach(rememberGarageOrder);
  const ids = state.garageOrder.filter((id) => state.vehicles[id]);
  if (!ids.length) {
    list.innerHTML = `<p class="empty">Aucun véhicule détecté pour l’instant…</p>`;
    updateHero();
    return;
  }
  list.innerHTML = "";
  ids.forEach((id) => {
    const v = state.vehicles[id];
    const badge = vehicleBadge(v);
    const row = document.createElement("div");
    row.className = vehicleRowClass(id);
    row.dataset.vehicleId = id;
    row.innerHTML = `
        <div class="vehicle-thumb" aria-hidden="true"></div>
        <div>
          <strong>${escapeHtml(v.model || "Véhicule")}</strong>
          <span>${escapeHtml(vehicleRowSubtitle(id))}</span>
        </div>
        <div class="assign-btns">
          <span class="${badge.cls}">${escapeHtml(badge.text)}</span>
          <button type="button" class="btn ghost tiny" data-assign="A" title="Piste A">A</button>
          <button type="button" class="btn ghost tiny" data-assign="B" title="Piste B">B</button>
        </div>
      `;
    row.addEventListener("click", () => selectVehicleForControl(id));
    row.querySelectorAll("[data-assign]").forEach((btn) => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        selectVehicleForControl(id, btn.dataset.assign);
      });
    });
    list.appendChild(row);
  });
  updateHero();
}

/** Met à jour badge/classes sur place — ne réordonne jamais le garage sur la télémétrie. */
export function patchVehicleRow(id) {
  const row = document.querySelector(`#vehicleList .vehicle-item[data-vehicle-id="${CSS.escape(id)}"]`);
  if (!row) {
    renderVehicles();
    return;
  }
  row.className = vehicleRowClass(id);
  const badgeEl = row.querySelector(".badge");
  const badge = vehicleBadge(state.vehicles[id] || {});
  badgeEl.className = badge.cls;
  badgeEl.textContent = badge.text;
  row.querySelector("div > span").textContent = vehicleRowSubtitle(id);
}

// ——— commandes ———

function sliderValue(root, sel) {
  return Number(root.querySelector(sel).value);
}

function setSlider(root, slider, label, value) {
  root.querySelector(slider).value = String(value);
  root.querySelector(label).textContent = String(value);
}

export function setCockpitSpeedUI(slot, value) {
  const root = cockpitEl(slot);
  setSlider(root, ".speed-slider", ".speed-value", value);
  updateGaugeCmd(root);
}

export function setCockpitLaneUI(slot, value) {
  const root = cockpitEl(slot);
  setSlider(root, ".lane-slider", ".lane-value", value);
  updateLaneVisual(root);
}

function collectLights(root) {
  const lights = {};
  root.querySelectorAll(".lights-grid .light-row").forEach((row) => {
    lights[row.dataset.channel] = {
      effect: row.querySelector('[data-field="effect"]').value,
      start: 0,
      end: 15,
      frequency: Number(row.querySelector('[data-field="frequency"]').value || 0),
    };
  });
  return lights;
}

function readCockpitSettings(slot) {
  const root = cockpitEl(slot);
  return {
    velocity: sliderValue(root, ".speed-slider"),
    acceleration: Number(root.querySelector(".accel-input").value || 1000),
    lane: sliderValue(root, ".lane-slider"),
    lights: collectLights(root),
  };
}

function applySettingsToCockpitUI(slot, settings) {
  const root = cockpitEl(slot);
  if (settings.velocity != null && !isUserEditing(root.querySelector(".speed-slider"))) {
    setCockpitSpeedUI(slot, settings.velocity);
  }
  const accelEl = root.querySelector(".accel-input");
  if (settings.acceleration != null && !isUserEditing(accelEl)) accelEl.value = settings.acceleration;
  if (settings.lane != null && !isUserEditing(root.querySelector(".lane-slider"))) {
    setCockpitLaneUI(slot, settings.lane);
  }
}

export async function sendSpeed(slot, { quiet } = {}) {
  const id = requireSlot(slot);
  const { velocity, acceleration } = readCockpitSettings(slot);
  await vehiclePost(id, "speed", { velocity, acceleration });
  if (!quiet) toast(`Piste ${slot}: vitesse ${velocity}`);
}

function lanePayload(offset, velocity) {
  return { offset, velocity: Math.max(0, velocity || 300), acceleration: 800 };
}

export async function sendLane(slot, { quiet } = {}) {
  const id = requireSlot(slot);
  const { lane, velocity } = readCockpitSettings(slot);
  await vehiclePost(id, "lane", lanePayload(lane, velocity));
  if (!quiet) toast(`Piste ${slot}: lane`);
}

async function sendLightsPreset(slot, preset) {
  const id = requireSlot(slot);
  state.lightPreset[slot] = preset;
  cockpitEl(slot).querySelectorAll(".light-presets .preset").forEach((b) => {
    b.classList.toggle("is-active", b.dataset.preset === preset);
  });
  updateCockpitChrome(slot);
  await vehiclePost(id, "lights", { preset });
  toast(`Piste ${slot}: feux ${preset}`);
}

async function sendLightsCustom(slot) {
  const id = requireSlot(slot);
  await vehiclePost(id, "lights", { lights: collectLights(cockpitEl(slot)) });
  toast(`Piste ${slot}: feux envoyés`);
}

/** STOP d'une piste : slider à 0 + panic côté serveur. */
export async function panicSlot(slot, vehicleId) {
  setCockpitSpeedUI(slot, 0);
  await vehiclePost(vehicleId, "panic");
}

/** STOP ALL = killswitch événementiel : un seul événement MQTT (topic panic) arrête toutes
 *  les voitures abonnées ; le serveur coupe aussi course / mapping / Hold. */
export async function panicAll() {
  SLOTS.forEach((slot) => setCockpitSpeedUI(slot, 0));
  try {
    const data = await post("/api/killswitch", { source: "ui" });
    toast(data.published ? "KILLSWITCH envoyé" : "KILLSWITCH local (MQTT hors ligne)");
  } catch (err) {
    // Secours : arrêt voiture par voiture
    logLine("err", `killswitch: ${err.message}`);
    const ids = assignedIds();
    await Promise.all(ids.map((id) => vehiclePost(id, "panic").catch((e) => logLine("err", e.message))));
    toast("STOP ALL (secours)");
  }
}

// ——— profils ———

async function applyProfileToSlot(profile, slot) {
  const id = requireSlot(slot);
  const s = profile.settings || {};
  applySettingsToCockpitUI(slot, s);
  if (s.velocity != null) {
    await vehiclePost(id, "speed", { velocity: s.velocity, acceleration: s.acceleration ?? 1000 });
  }
  if (s.lane != null) await vehiclePost(id, "lane", lanePayload(s.lane, s.velocity));
  if (s.lightPreset) await vehiclePost(id, "lights", { preset: s.lightPreset });
  else if (s.lights) await vehiclePost(id, "lights", { lights: s.lights });
}

export function renderProfiles() {
  const box = $("profileList");
  box.innerHTML = "";
  [...BUILTIN_PROFILES, ...loadCustomProfiles()].forEach((p) => {
    const row = document.createElement("div");
    row.className = "profile-item";
    row.innerHTML = `
      <div>
        <strong>${escapeHtml(p.name)}</strong>
        <span>${p.builtin ? "intégré" : "perso"} · v=${p.settings?.velocity ?? "?"} · ${escapeHtml(p.settings?.lightPreset || "feux custom")}</span>
      </div>
      <div class="profile-actions">
        <button type="button" class="btn ghost tiny" data-to="A">→ A</button>
        <button type="button" class="btn ghost tiny" data-to="B">→ B</button>
        <button type="button" class="btn accent tiny" data-to="both">A+B</button>
        ${p.builtin ? "" : '<button type="button" class="btn ghost tiny" data-del="1">✕</button>'}
      </div>
    `;
    row.querySelectorAll("[data-to]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const target = btn.dataset.to;
        try {
          if (target === "both") {
            const slots = SLOTS.filter((s) => state.slots[s]);
            if (!slots.length) {
              toast("Aucune piste assignée");
              return;
            }
            for (const s of slots) await applyProfileToSlot(p, s);
            toast(`Profil « ${p.name} » → A+B`);
          } else {
            await applyProfileToSlot(p, target);
            toast(`Profil « ${p.name} » → ${target}`);
          }
        } catch (err) {
          toastError(err);
        }
      });
    });
    row.querySelector("[data-del]")?.addEventListener("click", () => {
      saveCustomProfiles(loadCustomProfiles().filter((x) => x.id !== p.id));
      renderProfiles();
      toast("Profil supprimé");
    });
    box.appendChild(row);
  });
}

export function saveProfileFromSlot(name, slot) {
  if (!name) {
    toast("Donne un nom au profil");
    return false;
  }
  if (!state.slots[slot]) {
    toast(`Piste ${slot} vide`);
    return false;
  }
  const { velocity, acceleration, lane, lights } = readCockpitSettings(slot);
  const list = loadCustomProfiles();
  list.push({
    id: `custom-${Date.now()}`,
    name,
    builtin: false,
    settings: { velocity, acceleration, lane, lights },
  });
  saveCustomProfiles(list);
  renderProfiles();
  toast(`Profil « ${name} » sauvé`);
  return true;
}

// ——— câblage d'un cockpit ———

function buildLightsGrid(root) {
  const channels = state.meta?.lightChannels || [
    "frontGreen", "frontRed", "tail", "engineRed", "engineGreen", "engineBlue",
  ];
  const effects = state.meta?.lightEffects || ["off", "steady", "fade", "pulse", "flash", "strobe"];
  const options = effects.map((e) => `<option value="${e}">${e}</option>`).join("");
  root.querySelector(".lights-grid").innerHTML = channels
    .map(
      (ch) => `<div class="light-row" data-channel="${ch}">
        <div class="name">${ch}</div>
        <select data-field="effect">${options}</select>
        <input data-field="frequency" type="number" min="0" max="255" value="10" title="fréquence" />
      </div>`
    )
    .join("");
}

export function wireCockpit(slot) {
  const root = cockpitEl(slot);
  const q = (sel) => root.querySelector(sel);
  /** Bouton → action async ; les erreurs (sauf « piste vide ») finissent en toast. */
  const onClick = (sel, action) => q(sel).addEventListener("click", () => {
    Promise.resolve().then(action).catch(toastError);
  });

  q(".speed-presets").innerHTML = [0, 400, 600, 800, 1000]
    .map((v) => `<button class="btn ghost" type="button" data-v="${v}">${v}</button>`)
    .join("");
  q(".light-presets").innerHTML = LIGHT_PRESET_BTNS
    .map((p) => `<button class="preset ${p.cls}" type="button" data-preset="${p.id}">${p.label}</button>`)
    .join("");
  buildLightsGrid(root);

  const speedSlider = q(".speed-slider");
  let speedTimer = null;
  speedSlider.addEventListener("input", () => {
    q(".speed-value").textContent = speedSlider.value;
    updateCockpitChrome(slot);
    clearTimeout(speedTimer);
    speedTimer = setTimeout(() => sendSpeed(slot).catch(toastError), 180);
  });
  q(".speed-presets").querySelectorAll("button").forEach((btn) => {
    btn.addEventListener("click", () => {
      setCockpitSpeedUI(slot, btn.dataset.v);
      updateCockpitChrome(slot);
      sendSpeed(slot).catch(toastError);
    });
  });

  const laneSlider = q(".lane-slider");
  laneSlider.addEventListener("input", () => {
    q(".lane-value").textContent = laneSlider.value;
    updateLaneVisual(root);
  });
  // Boutons rapides de voie : règle l'offset puis envoie tout de suite.
  q(".lane-quick").innerHTML = LANE_QUICK
    .map((v) => `<button class="btn ghost" type="button" data-lane="${v}">${v > 0 ? "+" : v < 0 ? "−" : ""}${Math.abs(v)}</button>`)
    .join("");
  q(".lane-quick").querySelectorAll("button").forEach((btn) => {
    btn.addEventListener("click", () => {
      setCockpitLaneUI(slot, Number(btn.dataset.lane));
      sendLane(slot).catch(toastError);
    });
  });
  updateLaneVisual(root);
  updateGaugeCmd(root);
  onClick(".btn-lane", () => sendLane(slot));
  onClick(".btn-lane-cancel", () => vehiclePost(requireSlot(slot), "cancel-lane"));

  q(".light-presets").querySelectorAll("button").forEach((btn) => {
    btn.addEventListener("click", () => sendLightsPreset(slot, btn.dataset.preset).catch(toastError));
  });
  onClick(".btn-lights", () => sendLightsCustom(slot));

  onClick(".btn-connect", async () => {
    await vehiclePost(requireSlot(slot), "connect", { enable: true });
    toast(`Connect ${slot}`);
  });
  onClick(".btn-disconnect", () => vehiclePost(requireSlot(slot), "connect", { enable: false }));
  onClick(".btn-assert", async () => {
    await vehiclePost(requireSlot(slot), "assert");
    toast(`Réappliqué ${slot}`);
  });
  onClick(".btn-panic", async () => {
    await panicSlot(slot, requireSlot(slot));
    toast(`STOP ${slot}`);
  });
  q(".btn-clear-slot").addEventListener("click", () => clearSlot(slot));

  q(".hold-toggle-input").addEventListener("change", async (e) => {
    try {
      const enable = e.target.checked;
      const data = await vehiclePost(requireSlot(slot), "hold", { enable, hz: state.holdHz || 3 });
      applySnapshot(data.state);
      toast(enable ? `Hold ${slot} · ${state.holdHz} Hz` : `Hold ${slot} off`);
      pushEvent(`Hold ${slot} ${enable ? "ON" : "OFF"} @ ${state.holdHz} Hz`);
    } catch (err) {
      e.target.checked = false;
      toastError(err);
    }
  });

  q(".btn-kb-focus")?.addEventListener("click", () => {
    state.manualSlot = slot;
    updateFleetCount();
    toast(`Clavier → piste ${slot}`);
  });

  startSpeedSampler();
}
