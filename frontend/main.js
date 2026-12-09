// Point d'entrée de l'UI : navigation entre vues, boutons globaux, démarrage.
//
// Modules :
//   state.js       état partagé + constantes
//   ui.js / api.js utilitaires DOM et REST
//   connection.js  snapshot serveur, WebSocket, connexion MQTT auto, vue Config (broker)
//   cockpit.js     pistes A/B, garage, feux, Hold, profils
//   keyboard.js    conduite WASD
//   track.js       circuit SVG, mapping, maps sauvegardées, course auto
//   chrono.js      chronomètre manuel (+ écarts, miroirs data-chrono)
//   charts.js      graphiques canvas (historique vitesse, profil de vitesse)

import { api, dbg, post, vehiclePost } from "./api.js";
import { stopChrono, wireChrono } from "./chrono.js";
import {
  loadSlots, panicAll, panicSlot, redrawSpeedHistory, refreshAllCockpits, renderProfiles, requireSlot,
  saveProfileFromSlot, setPilotFocus, updateHero, wireCockpit,
} from "./cockpit.js";
import { applySnapshot, autoBoot, connectWs, startStatePoll, wireConnection } from "./connection.js";
import { wireKeyboard } from "./keyboard.js";
import { SLOTS, state } from "./state.js";
import { renderSpeedProfile, renderTrackMap, wireTrack } from "./track.js";
import { $, escapeHtml, logLine, toast, toastError, watchUserEditing } from "./ui.js";

const CONFIG_TAB_KEY = "hyperdrive.configTab.v1";

/** Sidebar Config : un seul panneau visible à la fois (mémorisé localement). */
function setConfigTab(name) {
  const tabs = [...document.querySelectorAll("[data-config-tab]")];
  if (!tabs.some((b) => b.dataset.configTab === name)) name = "garage";
  state.configTab = name;
  tabs.forEach((b) => b.classList.toggle("is-active", b.dataset.configTab === name));
  document.querySelectorAll("[data-config-panel]").forEach((p) => {
    p.hidden = p.dataset.configPanel !== name;
  });
  try { localStorage.setItem(CONFIG_TAB_KEY, name); } catch { /* ignore */ }
}

function wireConfigSidebar() {
  document.querySelectorAll("[data-config-tab]").forEach((btn) => {
    btn.addEventListener("click", () => setConfigTab(btn.dataset.configTab));
  });
  let saved = "garage";
  try { saved = localStorage.getItem(CONFIG_TAB_KEY) || "garage"; } catch { /* ignore */ }
  setConfigTab(saved);
}

/** Sélecteur A / B / Double : choisit la piste affichée en Pilotage. */
function wirePilotFocus() {
  document.querySelectorAll(".veh-sel").forEach((btn) => {
    btn.addEventListener("click", () => setPilotFocus(btn.dataset.slot));
  });
  setPilotFocus(state.slots.A || !state.slots.B ? "A" : "B");
}

function setView(name) {
  state.view = name;
  document.querySelectorAll(".nav-btn").forEach((b) => {
    b.classList.toggle("is-active", b.dataset.view === name);
  });
  document.querySelectorAll("[data-view-panel]").forEach((panel) => {
    const on = panel.dataset.viewPanel === name;
    panel.classList.toggle("is-active", on);
    panel.hidden = !on;
  });
  // Le circuit suit l'onglet : Course → #raceMapHost ; Pilotage → colonne centrale #pilotMapHost.
  const dock = $("mapPanel");
  const host = name === "race" ? $("raceMapHost") : $("pilotMapHost");
  if (dock && host && dock.parentElement !== host) host.appendChild(dock);
  dock?.classList.toggle("in-race", name === "race");
  if (name === "pilot" || name === "race") renderTrackMap();
  // Les canvas n'ont une taille qu'une fois la vue visible
  requestAnimationFrame(() => {
    renderSpeedProfile();
    redrawSpeedHistory();
  });
}

function showDebugPath(logFile) {
  $("debugPath").innerHTML = `Fichier : <code>${escapeHtml(logFile)}</code>`;
}

/** Véhicule ciblé par la carte « héros » (sélection, sinon piste A). */
function heroVehicle() {
  const id = state.selectedId || state.slots.A || requireSlot("A");
  return { id, slot: SLOTS.find((s) => state.slots[s] === id) || "A" };
}

function wireGlobalButtons() {
  document.querySelectorAll(".nav-btn").forEach((btn) => {
    btn.addEventListener("click", () => setView(btn.dataset.view || "pilot"));
  });

  $("btnRacePanic").addEventListener("click", () => {
    stopChrono();
    panicAll().catch((err) => toast(err.message));
  });

  $("btnHeroConnect").addEventListener("click", async () => {
    try {
      await vehiclePost(heroVehicle().id, "connect", { enable: true });
      toast("Connect intent envoyé");
    } catch (err) {
      toastError(err);
    }
  });

  $("btnHeroPanic").addEventListener("click", async () => {
    try {
      const { id, slot } = heroVehicle();
      await panicSlot(slot, id);
      updateHero();
      toast("STOP");
    } catch (err) {
      toastError(err);
    }
  });

  $("btnSaveProfile").addEventListener("click", () => {
    if (saveProfileFromSlot($("profileName").value.trim(), $("profileTarget").value)) {
      $("profileName").value = "";
    }
  });

  $("btnClearLog").addEventListener("click", () => { $("log").innerHTML = ""; });
  $("btnClearEvents").addEventListener("click", () => { $("eventLog").innerHTML = ""; });

  $("btnDebugSnapshot").addEventListener("click", async () => {
    try {
      const data = await post("/api/debug/snapshot");
      toast("Snapshot écrit dans debug.log");
      logLine("in", `Snapshot réseau → ${data.logFile}`);
    } catch (err) {
      toast(err.message);
    }
  });

  $("btnDebugClear").addEventListener("click", async () => {
    try {
      await post("/api/debug/clear");
      toast("debug.log vidé");
    } catch (err) {
      toast(err.message);
    }
  });

  $("btnDebugOpenHint").addEventListener("click", async () => {
    try {
      const info = await api("/api/debug/info");
      showDebugPath(info.logFile);
      toast("Chemin debug.log affiché");
    } catch (err) {
      toast(err.message);
    }
  });
}

async function boot() {
  loadSlots();
  if (state.slots.A) state.selectedId = state.slots.A;
  setView("pilot");
  // WS + poll d'abord, pour rester synchronisé même si /api/state tarde.
  connectWs();
  startStatePoll();
  try {
    state.meta = await api("/api/meta");
  } catch {
    state.meta = null;
  }
  SLOTS.forEach(wireCockpit);
  wireKeyboard();
  wireTrack();
  wireChrono();
  wireConnection();
  wireGlobalButtons();
  wireConfigSidebar();
  wirePilotFocus();
  watchUserEditing(
    "mapPartCount", "mapSegIndex", "mapSegSpeed", "courseNameInput",
    "turnSpeedSlider", "preturnSpeedSlider", "straightMaxSlider", "lookaheadSlider",
    "holdHzSlider", "brokerHost", "brokerPort", "hostId", "mqttUsername", "mqttPassword",
    "manualId", "manualModel", "profileName"
  );
  renderProfiles();
  try {
    applySnapshot(await api("/api/state", { timeoutMs: 4000 }));
  } catch {
    refreshAllCockpits();
  }
  try {
    const info = await api("/api/debug/info");
    if (info.logFile) showDebugPath(info.logFile);
    dbg("INFO", "UI booted", { logFile: info.logFile });
  } catch {
    /* ignore */
  }
  await autoBoot();
}

boot();
