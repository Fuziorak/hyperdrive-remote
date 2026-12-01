// Circuit : snapshot piste, dessin SVG, mapping, bibliothèque de maps, course auto.

import { api, post } from "./api.js";
import { refreshAllCockpitChrome, requireSlot } from "./cockpit.js";
import { resetMappingState, state } from "./state.js";
import {
  $, clamp, clearFieldDirty, escapeHtml, isUserEditing, logLine,
  markFieldDirty, setFieldValue, setText, toast, toastError,
} from "./ui.js";

const SVG_NS = "http://www.w3.org/2000/svg";
const MAP_W = 420;
const MAP_H = 360;

// ——— réglages de course (sliders) ———

/** Un réglage = un slider + son affichage + une clé de state.track / de l'API race/settings. */
const RACE_SETTINGS = [
  { key: "straightMaxSpeed", slider: "straightMaxSlider", label: "straightMaxValue", max: 1000 },
  { key: "turnSpeed", slider: "turnSpeedSlider", label: "turnSpeedValue", max: 1000 },
  { key: "preturnSpeed", slider: "preturnSpeedSlider", label: "preturnSpeedValue", max: 1000 },
  { key: "lookaheadSegments", slider: "lookaheadSlider", label: "lookaheadValue", max: 3 },
];

function syncRaceSetting(cfg, value) {
  const el = $(cfg.slider);
  if (isUserEditing(el)) {
    state.track[cfg.key] = clamp(Number(el.value) || 0, 0, cfg.max);
    return;
  }
  const v = clamp(Number(value) || 0, 0, cfg.max);
  state.track[cfg.key] = v;
  setFieldValue(el, v);
  setText(cfg.label, v);
}

/** Met à jour les sliders depuis un objet {straightMaxSpeed, turnSpeed, …} (champs absents ignorés). */
export function syncRaceSettings(src) {
  RACE_SETTINGS.forEach((cfg) => {
    if (src[cfg.key] != null) syncRaceSetting(cfg, src[cfg.key]);
  });
}

function readRaceSettings() {
  const out = {};
  RACE_SETTINGS.forEach((cfg) => {
    out[cfg.key] = clamp(Number($(cfg.slider).value) || 0, 0, cfg.max);
  });
  return out;
}

function wireRaceSettings() {
  RACE_SETTINGS.forEach((cfg) => {
    const el = $(cfg.slider);
    if (!el) return;
    let timer = null;
    el.addEventListener("input", () => {
      const v = clamp(Number(el.value) || 0, 0, cfg.max);
      markFieldDirty(el);
      state.track[cfg.key] = v;
      setText(cfg.label, v);
      clearTimeout(timer);
      timer = setTimeout(async () => {
        try {
          const data = await post("/api/track/race/settings", { [cfg.key]: v });
          clearFieldDirty(el);
          applyTrackSnapshot(data.track);
        } catch (err) {
          toast(err.message);
        }
      }, 180);
    });
  });
}

// ——— snapshot serveur → état UI ———

export function applyTrackSnapshot(track) {
  if (!track) return;
  const t = state.track;
  t.mapping = !!track.mapping;
  t.raceActive = !!track.raceActive;
  t.mappingVehicle = track.mappingVehicle || null;
  t.raceVehicle = track.raceVehicle || null;
  t.startSegment = track.startSegment ?? 0;
  t.currentSegment = track.currentSegment ?? 0;
  // Pendant le mapping : ne jamais réinjecter une ancienne map sauvegardée
  if (t.mapping) {
    t.map = null;
    t.preview = track.preview ?? t.preview;
    t.courseName = null;
  } else {
    t.map = track.map || null;
    t.preview = track.preview || null;
    t.courseName = track.courseName || null;
  }
  t.latencyResult = track.latencyResult || null;
  t.lap1Count = track.lap1Count || 0;
  t.lap2Count = track.lap2Count || 0;
  t.lapsDone = track.lapsDone || 0;
  t.lapsRequired = track.lapsRequired || 2;
  t.lapLen = track.lapLen || 0;
  t.lastSample = track.lastSample || null;
  t.comparisons = track.comparisons || t.map?.comparisons || null;
  t.courses = track.courses || [];

  // Le champ « nombre de bouts » appartient à l'utilisateur (0 = auto) : jamais réécrit ici.
  t.partCount = track.partCount || track.map?.partCount || null;

  syncRaceSettings(track);
  if (track.raceProfile) t.raceProfile = track.raceProfile;
  setText("raceActiveMapName", t.courseName || (t.map ? "map chargée" : "—"));
  setText("raceSegHint", t.currentSegment ?? "—");
  updateMappingProgressUI();
  renderCourseSelect();
  renderTrackMap();
  refreshAllCockpitChrome();
}

export function updateMappingProgressUI() {
  const box = $("mappingProgressBox");
  const txt = $("mappingProgressText");
  const fill = $("mappingProgressFill");
  if (!box || !txt || !fill) return;
  const t = state.track;
  if (!t.mapping && !t.comparisons) {
    box.hidden = true;
    return;
  }
  box.hidden = false;
  if (t.comparisons && !t.mapping) {
    const c = t.comparisons;
    txt.textContent =
      `Map OK · ${c.segmentCount} bouts · confiance ${(c.meanConfidence * 100).toFixed(0)}%` +
      ` · match ${c.matchedCount}/${c.segmentCount}`;
    fill.style.width = "100%";
    return;
  }
  const need = t.lapsRequired || 2;
  const lap = Math.min((t.lapsDone || 0) + 1, need);
  const lap1 = t.lap1Count || 0;
  const lap2 = t.lap2Count || 0;
  const lapLen = t.lapLen || lap1;
  let pct;
  let detail;
  if ((t.lapsDone || 0) >= 1 && lapLen > 0) {
    pct = Math.min(100, Math.round(50 + (50 * lap2) / lapLen));
    detail = ` · tour2 ${lap2}/${lapLen} · ${lap1 + lap2}/${lapLen * 2} mesures`;
  } else {
    if (t.partCount) {
      pct = Math.min(50, Math.round((50 * lap1) / t.partCount));
      detail = ` · ${lap1}/${t.partCount} · cible ${t.partCount * 2} mesures`;
    } else {
      pct = Math.min(45, lap1 * 2);
      detail = ` · ${lap1} bouts · auto : fin du tour au 2e passage sur la ligne de départ`;
    }
  }
  txt.textContent = `Tour ${lap}/${need}${detail}`;
  fill.style.width = `${pct}%`;
}

// ——— bibliothèque de maps ———

export function renderCourseSelect() {
  const sel = $("courseSelect");
  if (!sel) return;
  const current = state.track.courseName || sel.value || "";
  const courses = state.track.courses || [];
  sel.innerHTML =
    `<option value="">— aucune —</option>` +
    courses
      .map((c) => `<option value="${escapeHtml(c.name)}">${escapeHtml(`${c.name} (${c.segmentCount || "?"} seg.)`)}</option>`)
      .join("");
  if (current && courses.some((c) => c.name === current)) sel.value = current;
  const nameInput = $("courseNameInput");
  if (state.track.courseName && nameInput && !nameInput.value) nameInput.value = state.track.courseName;
  renderRaceMapPicker();
}

function renderRaceMapPicker() {
  const list = $("raceMapList");
  if (!list) return;
  const courses = state.track.courses || [];
  if (!courses.length) {
    list.innerHTML = `<p class="hint">Aucune map sauvée — mappe puis Sauver map.</p>`;
    return;
  }
  const selected = state.track.courseName || "";
  list.innerHTML = courses
    .map(
      (c) => `<button type="button" class="race-map-item${c.name === selected ? " is-selected" : ""}" data-name="${escapeHtml(c.name)}">
          <strong>${escapeHtml(c.name)}</strong>
          <span>${c.segmentCount || "?"} bouts</span>
        </button>`
    )
    .join("");
  list.querySelectorAll(".race-map-item").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const name = btn.getAttribute("data-name");
      try {
        await loadNamedMap(name);
        toast(`Map prête: ${name} — Lancer la course`);
      } catch (err) {
        toast(err.message);
      }
    });
  });
}

async function saveNamedMap() {
  const name = ($("courseNameInput").value || "").trim() || $("courseSelect").value;
  if (!name) {
    toast("Donne un nom à la map");
    $("courseNameInput")?.focus();
    return;
  }
  const data = await post("/api/track/courses/save", { name });
  applyTrackSnapshot(data.track);
  $("courseNameInput").value = data.name || name;
  toast(`Map sauvée: ${data.name || name}`);
}

async function loadNamedMap(name) {
  const chosen = name || $("courseSelect").value || ($("courseNameInput").value || "").trim();
  if (!chosen) {
    toast("Choisis une map à charger");
    return;
  }
  const data = await post("/api/track/courses/load", { name: chosen });
  applyTrackSnapshot(data.track);
  $("courseNameInput").value = data.name || chosen;
  $("courseSelect").value = data.name || chosen;
  toast(`Map chargée: ${data.name || chosen}`);
}

// ——— dessin SVG ———

function activeTrackMap() {
  // Pendant le mapping, n'afficher que la preview live (pas l'ancienne map).
  return state.track.mapping ? state.track.preview : state.track.map;
}

function mapProject(x, y, bounds, pad = 36) {
  const minX = bounds?.minX ?? 0;
  const maxX = bounds?.maxX ?? 1;
  const minY = bounds?.minY ?? 0;
  const maxY = bounds?.maxY ?? 1;
  const spanX = Math.max(1e-6, maxX - minX);
  const spanY = Math.max(1e-6, maxY - minY);
  const scale = Math.min((MAP_W - pad * 2) / spanX, (MAP_H - pad * 2) / spanY);
  return {
    x: (MAP_W - spanX * scale) / 2 + (x - minX) * scale,
    y: (MAP_H - spanY * scale) / 2 + (y - minY) * scale,
  };
}

function pointsToSvg(points, bounds) {
  if (!points?.length) return "";
  return points
    .map((p, i) => {
      const q = mapProject(p.x, p.y, bounds);
      return `${i === 0 ? "M" : "L"}${q.x.toFixed(1)} ${q.y.toFixed(1)}`;
    })
    .join(" ");
}

function segmentPoints(seg) {
  if (Array.isArray(seg.path) && seg.path.length >= 2) return seg.path;
  return [{ x: seg.x0, y: seg.y0 }, { x: seg.x1, y: seg.y1 }];
}

function svgEl(tag, attrs) {
  const el = document.createElementNS(SVG_NS, tag);
  Object.entries(attrs).forEach(([k, v]) => el.setAttribute(k, v));
  return el;
}

function mapStatusText(map, segs) {
  const t = state.track;
  if (t.mapping) {
    const need = t.lapsRequired || 2;
    const lap = Math.min(t.lapsDone + 1, need);
    const ls = t.lastSample;
    const sampleTxt = ls ? ` · L/R ${ls.left}/${ls.right}` : "";
    if (t.lapsDone >= 1) {
      const n = t.lapLen || t.lap1Count || "?";
      return `Mapping tour ${lap}/${need} · bout #${t.currentSegment} · tour2 ${t.lap2Count || 0}/${n} (tout enregistré)${sampleTxt}`;
    }
    return `Mapping tour ${lap}/${need} · bout #${t.currentSegment} · ${t.lap1Count || 0} bouts${sampleTxt}`;
  }
  if (t.raceActive) return `Course map · segment ${t.currentSegment}`;
  if (segs.length) {
    const cname = t.courseName ? ` · ${t.courseName}` : "";
    return `Circuit prêt${cname} · ${segs.length} bouts · ${turnSummaryText(map)} · clic = bout`;
  }
  return "Aucune map — lance un mapping ou charge une course sauvée";
}

/** Bilan des virages : une boucle fermée fait 4 quarts de tour nets (0 pour un circuit en 8). */
function turnSummaryText(map) {
  const s = map?.turnSummary;
  if (!s) return "virages ?";
  const base = `${s.rights} D / ${s.lefts} G`;
  return s.closed
    ? `${base} ✓`
    : `${base} = ${Math.abs(s.netQuarters) * 90}° ≠ 360° ⚠ corrige un bout (clic)`;
}

const TURN_LABELS = { straight: "droit", left: "virage gauche", right: "virage droite" };

function showSegmentPopover(seg) {
  const pop = $("segPopover");
  const body = $("segPopBody");
  if (!pop || !body) return;
  pop.hidden = false;
  pop.dataset.segId = String(seg.id);
  pop.querySelectorAll("[data-turn]").forEach((b) => {
    b.classList.toggle("is-active", seg.turnLocked ? b.dataset.turn === seg.turn : b.dataset.turn === "auto");
  });
  setText(
    "segPopTitle",
    `Segment ${seg.id} · ${TURN_LABELS[seg.turn] || "?"}${seg.turnLocked ? " (corrigé)" : ""}${seg.startLine ? " · ligne de départ" : ""}`
  );
  const l1 = seg.lap1 ? `Tour1 L/R ${seg.lap1.left}/${seg.lap1.right}` : "";
  const l2 = seg.lap2 ? `Tour2 L/R ${seg.lap2.left}/${seg.lap2.right}` : "";
  const conf =
    seg.confidence != null
      ? `Confiance ${(Number(seg.confidence) * 100).toFixed(0)}%${seg.matched ? " · match" : " · écart"}`
      : "";
  body.textContent =
    `Bout #${seg.id ?? "?"}\n` +
    `Fusion L/R : ${seg.left} / ${seg.right}\n` +
    `${l1}${l1 && l2 ? "\n" : ""}${l2}\n` +
    `${conf}\n` +
    `Longueur : ${seg.length ?? "—"}\n` +
    `Vitesse max : ${seg.maxSpeed ?? "—"}\n` +
    `(SVG approximatif — pas une localisation GPS)`;
}

export function renderTrackMap() {
  const t = state.track;
  const base = $("mapTrackBase");
  const g = $("mapSegments");
  const labels = $("mapLabels");
  const car = $("mapCar");
  const latLabel = $("mapLatencyLabel");
  const map = activeTrackMap();
  const segs = map?.segments || [];

  setText("mapStatus", mapStatusText(map, segs));
  setText("mapStartLabel", segs.length && !t.mapping ? t.startSegment : segs.length ? "…" : "—");
  setText("mapPosLabel", segs.length ? t.currentSegment : "—");
  if (t.latencyResult) {
    latLabel.textContent = `${t.latencyResult.elapsedMs} ms`;
  } else if (latLabel.dataset.pending === "1") {
    latLabel.textContent = "…";
  } else {
    latLabel.textContent = latLabel.textContent || "—";
  }

  base.innerHTML = "";
  g.innerHTML = "";
  labels.innerHTML = "";
  if (!segs.length) {
    car.hidden = true;
    return;
  }

  const bounds = map.bounds || {};
  const fullPath =
    Array.isArray(map.path) && map.path.length >= 2
      ? map.path
      : segs.flatMap((seg, i) => (i === 0 ? segmentPoints(seg) : segmentPoints(seg).slice(1)));
  if (fullPath.length >= 2) {
    const d = pointsToSvg(fullPath, bounds);
    base.appendChild(svgEl("path", { d, class: "map-track-outline" }));
    base.appendChild(svgEl("path", { d, class: "map-track-lane" }));
  }

  segs.forEach((seg) => {
    const pts = segmentPoints(seg);
    const line = svgEl("path", { d: pointsToSvg(pts, bounds), "data-id": String(seg.id) });
    line.classList.add("map-seg", `turn-${seg.turn || "straight"}`);
    if (!t.mapping && seg.id === t.startSegment) line.classList.add("is-start");
    if (seg.id === t.currentSegment) line.classList.add("is-current");
    if (seg.turnLocked) line.classList.add("is-locked");
    if (seg.startLine) line.classList.add("is-start-line");
    line.addEventListener("click", () => {
      showSegmentPopover(seg);
      setFieldValue("mapSegIndex", seg.id, { force: true });
      setFieldValue("mapSegSpeed", seg.maxSpeed ?? 700, { force: true });
      // Un clic = départ direct, sans confirmation
      setStartSegment(Number(seg.id));
    });
    g.appendChild(line);

    if (pts.length && state.showSegNumbers !== false) {
      const mid = pts[Math.floor(pts.length / 2)];
      const q = mapProject(mid.x, mid.y, bounds);
      const label = svgEl("text", {
        x: q.x.toFixed(1),
        y: (q.y - 8).toFixed(1),
        "text-anchor": "middle",
        class: "map-seg-label",
      });
      label.textContent = String(seg.id);
      labels.appendChild(label);
    }
  });

  const cur = segs[t.currentSegment] || segs[0];
  const pts = segmentPoints(cur);
  const mid = pts[Math.floor(pts.length / 2)];
  const q = mapProject(mid.x, mid.y, bounds);
  car.setAttribute("cx", q.x);
  car.setAttribute("cy", q.y);
  car.hidden = false;

  const idx = Number($("mapSegIndex").value) || 0;
  if (segs[idx]) setFieldValue("mapSegSpeed", segs[idx].maxSpeed ?? 700);
}

/** Clic sur un segment : devient le départ tout de suite (pas de confirmation). */
async function setStartSegment(idx) {
  if (Number.isNaN(idx)) return;
  if (state.track.mapping || !state.track.map?.segments?.length) return;
  if (state.track.raceActive) {
    toast("Course en cours — arrête-la pour changer le départ");
    return;
  }
  try {
    const data = await post("/api/track/start-segment", { index: idx });
    applyTrackSnapshot(data.track);
    toast(`Départ = segment ${idx}`);
  } catch (err) {
    toast(err.message);
  }
}

function setMapZoom(zoom) {
  state.mapZoom = zoom;
  const svg = $("mapSvg");
  if (svg) svg.style.transform = `scale(${zoom})`;
}

/** Nombre de bouts saisi ; 0 = auto (détection de la ligne de départ). */
function readPartCount() {
  return clamp(Math.round(Number($("mapPartCount").value) || 0), 0, 50);
}

function partCountHint(n) {
  return n ? `${n} bouts` : "auto";
}

// ——— câblage des boutons ———

export function wireTrack() {
  wireRaceSettings();

  $("mapPartCount").addEventListener("input", () => {
    const n = readPartCount();
    markFieldDirty("mapPartCount");
    setText("mapPartCountHint", partCountHint(n));
  });

  $("btnLatency").addEventListener("click", async () => {
    try {
      const id = requireSlot("A");
      $("mapLatencyLabel").dataset.pending = "1";
      setText("mapLatencyLabel", "…");
      const data = await post("/api/track/latency", { vehicleId: id, maxSpeed: 1000, accel: 2000 });
      applyTrackSnapshot(data.track);
      toast("Accel max → stop au 1er wheelDistance");
    } catch (err) {
      toastError(err);
    }
  });

  $("btnMapStart").addEventListener("click", async () => {
    try {
      const id = requireSlot("A");
      const partCount = readPartCount();
      // Un seul appel atomique : garde le mapping actif même si le publish vitesse rate.
      const data = await post("/api/track/mapping/start", { vehicleId: id, cruiseSpeed: 300, partCount });
      resetMappingState();
      state.track.mapping = true;
      clearFieldDirty("mapPartCount");
      applyTrackSnapshot(data.track);
      toast(
        data.speedOk === false
          ? `Mapping démarré (vitesse non publiée: ${data.speedError || "MQTT?"})`
          : `Mapping démarré · ${partCountHint(partCount)} · 300 max`
      );
      logLine("ok", `Mapping ON ${id} · bouts=${partCountHint(partCount)}`);
    } catch (err) {
      toastError(err);
    }
  });

  $("btnMapStop").addEventListener("click", async () => {
    try {
      // Stop map = effacer les mesures et reprendre à 0 (pas de finalisation)
      const data = await post("/api/track/mapping/stop", { finalize: false });
      resetMappingState();
      state.track.mapping = false;
      applyTrackSnapshot(data.track);
      toast("Mapping effacé — reprise à 0");
    } catch (err) {
      toast(err.message);
    }
  });

  $("btnRacePickMap").addEventListener("click", async () => {
    try {
      const data = await api("/api/track/courses");
      applyTrackSnapshot(data.track);
      const picker = $("raceMapPicker");
      picker.hidden = false;
      picker.scrollIntoView({ behavior: "smooth", block: "nearest" });
      toast("Choisis une map dans la liste");
    } catch (err) {
      toast(err.message);
    }
  });

  $("btnLaunchRace").addEventListener("click", async () => {
    try {
      if (!state.track.map?.segments?.length) {
        toast("Choisis d’abord une map via Course map");
        $("btnRacePickMap").click();
        return;
      }
      const settings = readRaceSettings();
      const id = requireSlot("A");
      await post("/api/track/race/settings", settings);
      const data = await post("/api/track/race/start", { vehicleId: id });
      applyTrackSnapshot(data.track);
      $("raceMapPicker").hidden = true;
      toast(
        `Course · droits ${settings.straightMaxSpeed} · avant virage ${settings.preturnSpeed} · virages ${settings.turnSpeed}`
      );
    } catch (err) {
      toastError(err);
    }
  });

  $("btnRaceMappedStop").addEventListener("click", async () => {
    try {
      const data = await post("/api/track/race/stop");
      applyTrackSnapshot(data.track);
      toast("Course map stoppée");
    } catch (err) {
      toast(err.message);
    }
  });

  $("btnRebuildMap").addEventListener("click", async () => {
    try {
      const data = await post("/api/track/rebuild");
      applyTrackSnapshot(data.track);
      toast(`Circuit recalculé · ${turnSummaryText(data.track?.map)}`);
    } catch (err) {
      toast(err.message);
    }
  });

  $("btnMapSegSpeed").addEventListener("click", async () => {
    try {
      const index = Number($("mapSegIndex").value) || 0;
      const maxSpeed = Number($("mapSegSpeed").value) || 700;
      const data = await post("/api/track/segment-speed", { index, maxSpeed });
      applyTrackSnapshot(data.track);
      toast(`Segment ${index} → ${maxSpeed}`);
    } catch (err) {
      toast(err.message);
    }
  });

  $("btnCourseSave").addEventListener("click", () => saveNamedMap().catch((err) => toast(err.message)));
  $("btnCourseLoad").addEventListener("click", () => loadNamedMap().catch((err) => toast(err.message)));
  $("courseSelect").addEventListener("change", () => {
    const name = $("courseSelect").value;
    if (!name) return;
    $("courseNameInput").value = name;
    loadNamedMap(name).catch((err) => toast(err.message));
  });
  $("courseNameInput").addEventListener("keydown", (ev) => {
    if (ev.key !== "Enter") return;
    ev.preventDefault();
    saveNamedMap().catch((err) => toast(err.message));
  });

  $("btnCourseDelete").addEventListener("click", async () => {
    try {
      const name = $("courseSelect").value || ($("courseNameInput").value || "").trim();
      if (!name) {
        toast("Choisis une map");
        return;
      }
      if (!window.confirm(`Supprimer la map « ${name} » ?`)) return;
      const data = await post("/api/track/courses/delete", { name });
      applyTrackSnapshot(data.track);
      toast(`Map supprimée: ${name}`);
    } catch (err) {
      toast(err.message);
    }
  });

  $("chkSegNumbers").addEventListener("change", (e) => {
    state.showSegNumbers = !!e.target.checked;
    renderTrackMap();
  });
  $("btnMapZoomIn").addEventListener("click", () => setMapZoom(Math.min(2.5, state.mapZoom * 1.15)));
  $("btnMapZoomOut").addEventListener("click", () => setMapZoom(Math.max(0.6, state.mapZoom / 1.15)));
  $("btnMapResetView").addEventListener("click", () => setMapZoom(1));
  $("btnSegPopClose").addEventListener("click", () => { $("segPopover").hidden = true; });
  // Correction manuelle du type d'un bout (l'odométrie se trompe parfois sur un virage)
  $("segPopover").querySelectorAll("[data-turn]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const index = Number($("segPopover").dataset.segId);
      if (Number.isNaN(index)) return;
      try {
        const data = await post("/api/track/segment-turn", { index, turn: btn.dataset.turn });
        applyTrackSnapshot(data.track);
        const seg = data.track?.map?.segments?.[index];
        if (seg) showSegmentPopover(seg);
        toast(`Bout ${index} → ${btn.dataset.turn === "auto" ? "auto" : TURN_LABELS[btn.dataset.turn]} · ${turnSummaryText(data.track?.map)}`);
      } catch (err) {
        toast(err.message);
      }
    });
  });
  $("btnSegSetStart").addEventListener("click", () => {
    const idx = Number($("segPopover").dataset.segId);
    if (!Number.isNaN(idx)) setStartSegment(idx);
  });
}

