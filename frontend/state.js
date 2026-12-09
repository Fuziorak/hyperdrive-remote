// État partagé de l'UI + constantes. Aucune logique DOM ici.

export const STORAGE_KEY = "hyperdrive.profiles.v1";
export const SLOTS_KEY = "hyperdrive.slots.v1";
export const SLOTS = ["A", "B"];

export const BUILTIN_PROFILES = [
  {
    id: "builtin-course",
    name: "Course",
    builtin: true,
    settings: { velocity: 800, acceleration: 1500, lane: 0, lightPreset: "green" },
  },
  {
    id: "builtin-red",
    name: "Feux rouge",
    builtin: true,
    settings: { velocity: 0, acceleration: 1000, lane: 0, lightPreset: "red" },
  },
  {
    id: "builtin-flag",
    name: "Flag queue flash",
    builtin: true,
    settings: { velocity: 0, acceleration: 1000, lane: 0, lightPreset: "tailFlash" },
  },
];

export const LIGHT_PRESET_BTNS = [
  { id: "off", label: "Off", cls: "" },
  { id: "green", label: "Vert", cls: "green" },
  { id: "red", label: "Rouge", cls: "red" },
  { id: "blue", label: "Bleu", cls: "blue" },
  { id: "police", label: "Police", cls: "police" },
  { id: "tailFlash", label: "Queue flash ★", cls: "flash" },
  { id: "strobe", label: "Strobe", cls: "strobe" },
];

export const state = {
  vehicles: {},
  /** Ordre fixe d'apparition dans le garage (ne pas trier par lastSeen). */
  garageOrder: [],
  meta: null,
  mqttConnected: false,
  hold: {},
  holdHz: 3,
  holdStats: {},
  conflicts: {},
  /** Dernière notif de conflit par véhicule (anti-spam). */
  conflictNotifiedAt: {},
  lightPreset: { A: null, B: null },
  view: "pilot",
  /** Piste affichée dans la vue Pilotage (A | B). */
  pilotSlot: "A",
  /** Onglet actif de la sidebar Config. */
  configTab: "garage",
  slots: { A: null, B: null },
  selectedId: null,
  autoBootDone: false,
  autoScanned: false,
  /** Conduite clavier WASD sur la piste active. */
  manualDrive: false,
  manualSlot: "A",
  mapZoom: 1,
  showSegNumbers: true,
  /** Affichage aux dimensions canoniques (mesures brutes inchangées côté serveur). */
  showCanonical: false,
  /** Cosmétique : forcer la fermeture visuelle (masque l'écart fin→début). Défaut = ouvert. */
  showClosedLoop: false,
  chrono: {
    running: false,
    startTs: 0,
    lapStartTs: 0,
    bestMs: null,
    laps: [],
    raf: null,
    frozenTotal: 0,
    frozenLap: 0,
  },
  track: {
    mapping: false,
    mappingVehicle: null,
    raceActive: false,
    raceVehicle: null,
    startSegment: 0,
    currentSegment: 0,
    map: null,
    preview: null,
    lastSample: null,
    latencyResult: null,
    lap1Count: 0,
    lap2Count: 0,
    lapsDone: 0,
    lapsRequired: 4,
    lapsMin: 2,
    locUncertain: false,
    lapLen: 0,
    comparisons: null,
    courseName: null,
    courses: [],
    /** Positions optionnelles d'autres véhicules { [vehicleId]: segmentIndex } si le serveur les fournit. */
    positions: null,
    partCount: null,
    straightMaxSpeed: 1000,
    turnSpeed: 300,
    preturnSpeed: 300,
    lookaheadSegments: 1,
    raceProfile: [],
  },
};

/** Remet à zéro les compteurs de mapping côté UI (nouveau mapping / effacement). */
export function resetMappingState() {
  Object.assign(state.track, {
    lap1Count: 0,
    lap2Count: 0,
    lapsDone: 0,
    lapLen: 0,
    preview: null,
    lastSample: null,
    currentSegment: 0,
    map: null,
    courseName: null,
    comparisons: null,
  });
}
