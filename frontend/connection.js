// Liaison serveur : snapshot /api/state, WebSocket d'événements, connexion MQTT auto, Hold Hz.

import { api, dbg, post } from "./api.js";
import {
  patchVehicleRow, refreshAllCockpitChrome, refreshAllCockpits, renderVehicles,
  rememberGarageOrder, selectVehicleForControl, updateFleetCount, updateHero, updateTelemetryFor,
} from "./cockpit.js";
import { resetMappingState, state } from "./state.js";
import {
  applyTrackSnapshot, renderCourseSelect, renderTrackMap, syncRaceSettings, updateMappingProgressUI,
} from "./track.js";
import {
  $, clearFieldDirty, isUserEditing, logLine, markFieldDirty, notify, pushEvent, setFieldValue,
  setText, toast,
} from "./ui.js";

const OFF_LAB_LABEL = "Hors Wi‑Fi hyperdrive";

function setMqttStatus(pill, label) {
  $("mqttPill").dataset.state = pill;
  if (label != null) setText("mqttLabel", label);
}

function syncHoldHzUI() {
  if (setFieldValue("holdHzSlider", state.holdHz)) setText("holdHzValue", state.holdHz);
}

// ——— snapshot complet ———

export function applySnapshot(snap) {
  if (!snap) return;
  state.mqttConnected = !!snap.mqttConnected;
  state.vehicles = snap.vehicles || {};
  Object.keys(state.vehicles).forEach(rememberGarageOrder);
  state.hold = snap.hold || {};
  if (snap.holdStats) state.holdStats = snap.holdStats;
  if (snap.conflicts) state.conflicts = snap.conflicts;
  const hzEl = $("holdHzSlider");
  if (isUserEditing(hzEl)) {
    state.holdHz = Number(hzEl.value) || state.holdHz;
  } else {
    if (snap.holdHz != null) state.holdHz = Number(snap.holdHz) || 3;
    syncHoldHzUI();
  }
  setMqttStatus(state.mqttConnected ? "on" : "off", state.mqttConnected ? `MQTT · ${snap.broker}` : "MQTT déconnecté");
  setText("scanLabel", snap.scanning ? "Scan en cours" : "Scan off");
  if (snap.hostId != null) setFieldValue("hostId", snap.hostId);
  if (snap.mqttUsername != null) setFieldValue("mqttUsername", snap.mqttUsername);
  if (snap.callerId) setText("callerIdLabel", snap.callerId);
  if (snap.track) applyTrackSnapshot(snap.track);
  renderVehicles();
  refreshAllCockpits();
  updateFleetCount();
}

// ——— connexion MQTT ———

async function startAutoScan() {
  try {
    await post("/api/discover", { enable: true });
    setText("scanLabel", "Scan en cours");
    logLine("in", "Scan automatique des véhicules");
  } catch (err) {
    logLine("err", `Scan auto: ${err.message}`);
  }
}

async function waitForMqtt(timeoutMs = 10000) {
  const start = Date.now();
  while (Date.now() - start < timeoutMs) {
    try {
      const snap = await api("/api/state");
      applySnapshot(snap);
      if (snap.mqttConnected) return true;
    } catch {
      /* ignore */
    }
    await new Promise((r) => setTimeout(r, 400));
  }
  return false;
}

async function connectBrokerRequest({ quiet = false, force = false } = {}) {
  const data = await post("/api/broker/connect", {
    brokerHost: $("brokerHost").value.trim() || "10.42.0.1",
    brokerPort: Number($("brokerPort").value) || 1883,
    hostId: $("hostId").value.trim() || "hyperdrive",
    mqttUsername: $("mqttUsername").value.trim(),
    mqttPassword: $("mqttPassword").value,
    force,
  });
  applySnapshot(data.state);
  if (!quiet && data.brokerReachable === false) {
    setMqttStatus("err", OFF_LAB_LABEL);
    logLine("err", "TCP 10.42.0.1:1883 inaccessible — reconnecte le Wi‑Fi SSID hyperdrive");
    toast("Pas sur le Wi‑Fi hyperdrive");
  }
  return data;
}

async function scanOnceConnected(message) {
  state.autoScanned = true;
  toast(message);
  await startAutoScan();
}

export async function autoBoot() {
  if (state.autoBootDone) return;
  state.autoBootDone = true;
  toast("Connexion au lab…");
  dbg("INFO", "autoBoot start");

  // Le warmup serveur a peut-être déjà connecté MQTT — ne pas attendre un ping lent.
  try {
    const snap = await api("/api/state", { timeoutMs: 2500 });
    applySnapshot(snap);
    if (snap.mqttConnected) {
      dbg("INFO", "autoBoot MQTT already up");
      await scanOnceConnected("Lab connecté · scan…");
      return;
    }
  } catch {
    /* ignore */
  }

  try {
    const ping = await api("/api/broker/ping", { timeoutMs: 2500 });
    if (ping.reachable === false) {
      setMqttStatus("err", OFF_LAB_LABEL);
      toast("Wi‑Fi hyperdrive requis");
      logLine("err", "Broker 10.42.0.1 injoignable — IP actuelle hors réseau lab");
      dbg("ERROR", "autoBoot: broker TCP unreachable");
    }
  } catch {
    /* ignore */
  }

  try {
    await connectBrokerRequest();
  } catch (err) {
    logLine("err", `Auto MQTT: ${err.message}`);
    dbg("ERROR", "autoBoot connect error", { error: err.message });
  }

  if (await waitForMqtt(15000)) {
    dbg("INFO", "autoBoot MQTT OK, starting scan");
    await scanOnceConnected("Lab connecté · scan…");
    return;
  }
  toast("MQTT pas prêt — reste sur hyperdrive puis Reconnecter MQTT");
  dbg("ERROR", "autoBoot failed after wait");
  logLine("err", "Toujours hors broker. Vérifie SSID hyperdrive (IP 10.42.0.x) puis Reconnecter MQTT");
}

// ——— événements WebSocket ———

function upsertVehicle(id, fields) {
  const isNew = !state.vehicles[id];
  state.vehicles[id] = { ...(state.vehicles[id] || { id }), ...fields, lastSeen: Date.now() / 1000 };
  rememberGarageOrder(id);
  return isNew;
}

function onMappingComplete(msg) {
  const t = state.track;
  t.mapping = false;
  t.lapsDone = 2;
  t.map = msg.map || null;
  t.preview = null;
  t.comparisons = msg.comparisons || msg.map?.comparisons || null;
  updateMappingProgressUI();
  renderTrackMap();
  refreshAllCockpitChrome();
  const c = t.comparisons;
  const total = msg.totalKept || (msg.lapLen || 0) * 2 || "";
  const confTxt = c ? ` · conf ${(c.meanConfidence * 100).toFixed(0)}% (${c.matchedCount}/${c.segmentCount})` : "";
  pushEvent(`Mapping terminé · ${total} mesures (2 tours)${confTxt}`, "notify");
  toast(`2 tours OK${total ? ` · ${total} mesures` : ""}${confTxt} — Sauver map`);
  // Propose un nom par défaut pour sauvegarder la map
  const input = $("courseNameInput");
  if (input) {
    if (!input.value.trim()) {
      const d = new Date();
      input.value = `map-${String(d.getHours()).padStart(2, "0")}${String(d.getMinutes()).padStart(2, "0")}`;
    }
    input.focus();
    input.select();
  }
}

function onMappingProgress(msg) {
  const t = state.track;
  t.mapping = true;
  t.lap1Count = msg.lap1Count ?? t.lap1Count;
  t.lap2Count = msg.lap2Count ?? 0;
  t.lapsDone = msg.lapsDone ?? t.lapsDone;
  t.lapsRequired = msg.lapsRequired ?? 2;
  t.lapLen = msg.lapLen ?? t.lapLen;
  t.currentSegment = msg.currentSegment ?? msg.segmentId ?? t.currentSegment;
  if (msg.preview) t.preview = msg.preview;
  if (msg.sample) {
    t.lastSample = msg.sample;
    const sid = msg.segmentId ?? msg.sample.id ?? "?";
    const conf = msg.confidence != null ? ` conf=${Math.round(msg.confidence * 100)}%` : "";
    const match = msg.matched === false ? " ≠" : msg.matched ? " =" : "";
    logLine(
      "in",
      `Map T${(msg.lapsDone || 0) + 1} bout #${sid} L/R ${msg.sample.left}/${msg.sample.right}${match}${conf}${msg.kept ? " (gardé)" : ""}`
    );
  }
  if (msg.lapClosed || (msg.lapsDone === 1 && msg.lap2Count === 1)) {
    toast("Tour 1 OK — enregistrement du tour 2…");
  }
  updateMappingProgressUI();
  renderTrackMap();
  refreshAllCockpitChrome();
}

/** Handlers par type d'événement émis par MqttBridge / TrackController. */
const HANDLERS = {
  hello: (msg) => applySnapshot(msg.state),

  mqttConnected(msg) {
    state.mqttConnected = true;
    setMqttStatus("on", `MQTT · ${msg.broker}`);
    logLine("in", `Connecté au broker ${msg.broker}`);
    toast("MQTT connecté");
    // Connexion arrivée après le timeout auto : on scanne quand même
    if (!state.autoScanned) {
      state.autoScanned = true;
      startAutoScan();
    }
  },
  mqttDisconnected(msg) {
    // Pas de reconnexion forcée côté UI : le serveur s'en charge (forcer tuait le handshake).
    state.mqttConnected = false;
    setMqttStatus("off", "MQTT déconnecté · reconnexion…");
    logLine("err", `MQTT déconnecté (${msg.reason || "?"}) — reconnexion auto serveur`);
  },
  mqttError(msg) {
    setMqttStatus("err");
    logLine("err", msg.message || "Erreur MQTT");
    toast(msg.message || "Erreur MQTT");
  },
  scanning: (msg) => setText("scanLabel", msg.value ? "Scan en cours" : "Scan off"),
  mqttOut: (msg) => logLine("out", `→ ${msg.topic} ${JSON.stringify(msg.payload)}`),
  subscription: (msg) => logLine("in", `Subscriptions dynamiques pour ${msg.vehicleId}`),
  assertControl: (msg) => logLine("out", `Réassert contrôle ${msg.vehicleId}`),

  vehicleDiscovered(msg) {
    const id = msg.vehicleId;
    const prev = state.vehicles[id] || {};
    const isNew = upsertVehicle(id, { model: msg.model || prev.model, rssi: msg.rssi ?? prev.rssi });
    if (isNew) {
      renderVehicles();
      logLine("in", `Véhicule découvert: ${id} (${msg.model || "?"})`);
      pushEvent(`Découvert ${id}`, "notify");
      updateFleetCount();
    } else {
      patchVehicleRow(id);
    }
  },
  vehicleUpdate(msg) {
    const id = msg.vehicleId;
    if (upsertVehicle(id, msg.state)) renderVehicles();
    else patchVehicleRow(id);
    updateTelemetryFor(id);
    if (state.selectedId === id || state.slots.A === id) updateHero();
  },
  wheelDistance(msg) {
    const v = state.vehicles[msg.vehicleId];
    if (!v) return;
    v.wheelDistance = { left: msg.left, right: msg.right };
    updateTelemetryFor(msg.vehicleId);
  },

  holdChanged(msg) {
    state.hold[msg.vehicleId] = !!msg.enabled;
    if (msg.holdHz != null) state.holdHz = Number(msg.holdHz) || state.holdHz;
    if (msg.holdStats) state.holdStats[msg.vehicleId] = msg.holdStats;
    refreshAllCockpits();
  },
  holdHzSet(msg) {
    state.holdHz = Number(msg.holdHz) || 3;
    syncHoldHzUI();
    refreshAllCockpitChrome();
  },
  holdTick(msg) {
    if (msg.holdHz != null) state.holdHz = Number(msg.holdHz) || state.holdHz;
    if (msg.holdStats) state.holdStats = msg.holdStats;
    if (msg.hold) state.hold = msg.hold;
    refreshAllCockpitChrome();
  },
  intentConflict(msg) {
    if (!msg.vehicleId) return;
    const { command, localValue, foreignValue, foreignCallerId, holdActive } = msg;
    state.conflicts[msg.vehicleId] = {
      command, localValue, foreignValue, foreignCallerId, holdActive, ts: msg.ts || Date.now() / 1000,
    };
    refreshAllCockpitChrome();
    // Anti-spam : une notif max toutes les 3 s pour le même véhicule
    const now = Date.now();
    if (now - (state.conflictNotifiedAt[msg.vehicleId] || 0) > 3000) {
      state.conflictNotifiedAt[msg.vehicleId] = now;
      notify(`Conflit MQTT · ${command} (${foreignCallerId})`, "warn");
      pushEvent(`Conflit ${msg.vehicleId}: ${command} local=${localValue} ext=${foreignValue}`);
    }
  },

  mappingStarted(msg) {
    resetMappingState();
    state.track.mapping = true;
    state.track.raceActive = false;
    state.track.mappingVehicle = msg.vehicleId || null;
    toast(`Mapping ${msg.vehicleId} · anciennes données ignorées`);
    updateMappingProgressUI();
    renderTrackMap();
    refreshAllCockpitChrome();
  },
  mappingSkippedFirst: () => logLine("in", "Mapping: 1ʳᵉ mesure wheelDistance ignorée"),
  mappingProgress: onMappingProgress,
  mappingLapClosed(msg) {
    pushEvent(`Tour 1 OK · ${msg.lapLen} bouts → tour 2`, "notify");
    toast(`Tour 1 terminé (${msg.lapLen} bouts)`);
  },
  mappingCelebrate(msg) {
    toast(`Stop + strobe ${msg.durationSec || 5}s`);
    logLine("ok", `Mapping fini · strobe ${msg.durationSec || 5}s`);
  },
  mappingComplete: onMappingComplete,
  mappingStopped(msg) {
    state.track.mapping = false;
    if (msg.map) state.track.map = msg.map;
    renderTrackMap();
  },
  mappingCleared(msg) {
    resetMappingState();
    state.track.mapping = false;
    if (msg.courses) state.track.courses = msg.courses;
    renderCourseSelect();
    renderTrackMap();
    toast("Mapping effacé — reprise à 0");
  },
  partCountSet(msg) {
    state.track.partCount = msg.partCount;
  },

  latencyStarted() {
    $("mapLatencyLabel").dataset.pending = "1";
    setText("mapLatencyLabel", "…");
    toast("Test latence…");
  },
  latencyResult(msg) {
    state.track.latencyResult = msg.result || null;
    $("mapLatencyLabel").dataset.pending = "0";
    if (msg.result) {
      setText("mapLatencyLabel", `${msg.result.elapsedMs} ms`);
      toast(`Latence ${msg.result.elapsedMs} ms`);
      logLine("in", `Latence wheelDistance: ${msg.result.elapsedMs} ms`);
    }
  },

  raceStarted(msg) {
    state.track.raceActive = true;
    state.track.raceVehicle = msg.vehicleId || state.track.raceVehicle;
    state.track.currentSegment = msg.currentSegment ?? state.track.startSegment;
    toast("Course map démarrée");
    pushEvent("Course démarrée", "notify");
    setText("raceSpeedHint", msg.targetSpeed ?? "—");
    renderTrackMap();
    refreshAllCockpitChrome();
  },
  raceStopped() {
    state.track.raceActive = false;
    state.track.raceVehicle = null;
    toast("Course map stoppée");
    renderTrackMap();
    refreshAllCockpitChrome();
  },
  raceLights: (msg) => logLine("ok", `Feux course · ${msg.preset || "?"}`),
  raceSpeedsSet(msg) {
    if (msg.raceProfile) state.track.raceProfile = msg.raceProfile;
    syncRaceSettings(msg);
  },
  mapPosition(msg) {
    state.track.currentSegment = msg.currentSegment ?? 0;
    state.track.startSegment = msg.startSegment ?? state.track.startSegment;
    if (msg.partCount) state.track.partCount = msg.partCount;
    state.track.locUncertain = !!msg.locUncertain;
    setText("raceSegHint", state.track.currentSegment);
    if (msg.targetSpeed != null) setText("raceSpeedHint", msg.targetSpeed);
    logLine(
      msg.matched === false ? "err" : "in",
      `Bout ${msg.finishedSegment}→${msg.currentSegment} · ${msg.turn || "?"} @${msg.targetSpeed}` +
        (msg.matched === false ? " (bruité ≤1.3)" : "") +
        (msg.resynced ? " · recalé START" : "") +
        (msg.locUncertain ? " · position incertaine" : "")
    );
    renderTrackMap();
  },
  manualOverride(msg) {
    const stopped = (msg.stopped || []).join(", ");
    Object.assign(state.track, { raceActive: false, mapping: false, raceVehicle: null, mappingVehicle: null });
    toast(stopped ? `Contrôle manuel · stop ${stopped}` : "Contrôle manuel");
    pushEvent(`Contrôle manuel (${stopped || "override"})`, "notify");
    logLine("ok", `Priorité cockpit (${stopped || "override"})`);
    updateMappingProgressUI();
    renderTrackMap();
    refreshAllCockpitChrome();
  },

  killswitch(msg) {
    Object.assign(state.track, { raceActive: false, mapping: false, raceVehicle: null, mappingVehicle: null });
    Object.keys(state.hold || {}).forEach((id) => { state.hold[id] = false; });
    const who = (msg.vehicles || []).join(", ") || "—";
    notify(`KILLSWITCH (${msg.source || "?"}) · vitesse 0`, "warn");
    pushEvent(`Killswitch ${msg.source || ""} → ${who}`, "notify");
    logLine("err", `KILLSWITCH reçu (source ${msg.source || "?"}) · ${who}`);
    updateMappingProgressUI();
    renderTrackMap();
    refreshAllCockpitChrome();
  },

  killswitchArmed(msg) {
    logLine(msg.armed ? "ok" : "err", `Killswitch ${msg.armed ? "armé" : "NON armé"} sur ${msg.vehicleId} (confirmé par le host)`);
  },

  avoidance(msg) {
    if (msg.action === "center") {
      pushEvent("Évitement terminé → retour au centre");
      logLine("ok", "Obstacle passé → voie centrale (offset 0)");
      return;
    }
    const side = msg.obstacleSide === "left" ? "gauche" : "droite";
    pushEvent(`Évitement : obstacle ${side} bout ${msg.obstacleSegment} → voie ${msg.offset > 0 ? "+" : ""}${msg.offset}`);
    logLine("ok", `Évitement bout ${msg.obstacleSegment} (${side}) → offset ${msg.offset}`);
  },

  mapStartSegment(msg) {
    state.track.startSegment = msg.startSegment ?? 0;
    state.track.currentSegment = msg.currentSegment ?? state.track.startSegment;
    renderTrackMap();
  },
  mapUpdated(msg) {
    state.track.map = msg.map || state.track.map;
    renderTrackMap();
  },
  courseSaved(msg) {
    state.track.courseName = msg.name || state.track.courseName;
    state.track.courses = msg.courses || state.track.courses;
    if (msg.map) state.track.map = msg.map;
    renderCourseSelect();
    renderTrackMap();
    toast(`Course sauvée: ${msg.name}`);
  },
  courseLoaded(msg) {
    Object.assign(state.track, {
      courseName: msg.name || null,
      map: msg.map || null,
      preview: null,
      courses: msg.courses || state.track.courses,
      startSegment: msg.startSegment ?? 0,
      currentSegment: msg.currentSegment ?? 0,
    });
    renderCourseSelect();
    renderTrackMap();
    toast(`Course chargée: ${msg.name}`);
  },
  courseDeleted(msg) {
    state.track.courses = msg.courses || [];
    if (state.track.courseName === msg.name) state.track.courseName = null;
    renderCourseSelect();
    toast(`Course supprimée: ${msg.name}`);
  },
};

export function connectWs() {
  const proto = location.protocol === "https:" ? "wss" : "ws";
  const ws = new WebSocket(`${proto}://${location.host}/ws`);
  ws.onopen = () => logLine("ok", "WebSocket connecté");
  ws.onmessage = (ev) => {
    let msg;
    try {
      msg = JSON.parse(ev.data);
    } catch {
      return;
    }
    try {
      HANDLERS[msg.type]?.(msg);
    } catch (err) {
      console.error(`event ${msg.type}`, err);
    }
  };
  ws.onclose = () => {
    logLine("err", "WebSocket fermé — reconnexion…");
    setTimeout(connectWs, 1500);
  };
}

/** Filet de sécurité si des événements WS ont été manqués (ex. MQTT prêt avant le JS de la page). */
export function startStatePoll() {
  setInterval(async () => {
    try {
      applySnapshot(await api("/api/state"));
    } catch {
      /* serveur arrêté / onglet en fermeture */
    }
  }, 2500);
}

// ——— boutons de la vue Config (broker, scan, ajout manuel, Hold Hz) ———

export function wireConnection() {
  $("btnConnect").addEventListener("click", async () => {
    try {
      toast("Reconnexion MQTT…");
      const data = await connectBrokerRequest({ force: true });
      if (await waitForMqtt(20000)) {
        await scanOnceConnected("MQTT OK · scan lancé");
      } else if (data.brokerReachable === false) {
        toast("Pas d’accès à 10.42.0.1 — vérifie hyperdrive");
      } else {
        toast("Broker joignable, handshake MQTT encore en cours…");
      }
    } catch (err) {
      toast(err.message);
    }
  });

  $("btnDisconnect").addEventListener("click", async () => {
    try {
      applySnapshot((await post("/api/broker/disconnect")).state);
    } catch (err) {
      toast(err.message);
    }
  });

  $("btnDiscover").addEventListener("click", async () => {
    try {
      await post("/api/discover", { enable: true });
      toast("Scan démarré");
    } catch (err) {
      toast(err.message);
    }
  });

  $("btnStopScan").addEventListener("click", () => {
    post("/api/discover", { enable: false }).catch((err) => toast(err.message));
  });

  $("btnAddManual").addEventListener("click", async () => {
    try {
      const id = $("manualId").value.trim();
      const data = await post("/api/vehicles/manual", {
        vehicleId: id,
        model: $("manualModel").value.trim() || null,
      });
      applySnapshot(data.state);
      if (id) await selectVehicleForControl(id);
      $("manualId").value = "";
    } catch (err) {
      toast(err.message);
    }
  });

  let hzTimer = null;
  $("holdHzSlider").addEventListener("input", () => {
    const hz = Number($("holdHzSlider").value) || 3;
    markFieldDirty("holdHzSlider");
    state.holdHz = hz;
    setText("holdHzValue", hz);
    refreshAllCockpitChrome();
    clearTimeout(hzTimer);
    hzTimer = setTimeout(async () => {
      try {
        const data = await post("/api/hold/hz", { hz });
        clearFieldDirty("holdHzSlider");
        applySnapshot(data.state);
      } catch (err) {
        toast(err.message);
      }
    }, 200);
  });
}
