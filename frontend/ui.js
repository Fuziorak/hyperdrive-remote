// Petits utilitaires DOM partagés : sélecteurs, toasts, journaux, champs de formulaire.

export const $ = (id) => document.getElementById(id);

export function setText(id, text) {
  const el = $(id);
  if (el) el.textContent = String(text);
}

export function clamp(n, lo, hi) {
  return Math.max(lo, Math.min(hi, n));
}

export function escapeHtml(s) {
  return String(s)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

export function formatMs(ms) {
  if (ms == null || Number.isNaN(ms)) return "—";
  const total = Math.max(0, ms);
  const m = Math.floor(total / 60000);
  const s = Math.floor((total % 60000) / 1000);
  const cs = Math.floor((total % 1000) / 10);
  return `${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}.${String(cs).padStart(2, "0")}`;
}

// ——— messages ———

let toastTimer = null;
export function toast(msg) {
  const el = $("toast");
  el.textContent = msg;
  el.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { el.hidden = true; }, 2400);
}

/** Affiche l'erreur sauf « no vehicle » (déjà signalé par requireSlot). */
export function toastError(err) {
  if (err && err.message !== "no vehicle") toast(err.message);
}

export function logLine(kind, text) {
  const logEl = $("log");
  const line = document.createElement("div");
  line.className = kind;
  line.textContent = `[${new Date().toLocaleTimeString()}] ${text}`;
  logEl.prepend(line);
  while (logEl.childElementCount > 200) logEl.lastChild.remove();
}

export function notify(msg, level) {
  const stack = $("notifyStack");
  if (!stack) return;
  const el = document.createElement("div");
  el.className = `notify${level === "warn" ? " warn" : level === "err" ? " err" : ""}`;
  el.textContent = msg;
  stack.prepend(el);
  setTimeout(() => el.remove(), 4200);
  while (stack.children.length > 5) stack.lastChild.remove();
}

export function pushEvent(text, kind) {
  const box = $("eventLog");
  if (!box) return;
  const row = document.createElement("div");
  row.className = "ev";
  row.innerHTML = `<strong>${escapeHtml(new Date().toLocaleTimeString())}</strong> ${escapeHtml(text)}`;
  box.prepend(row);
  while (box.children.length > 80) box.lastChild.remove();
  if (kind === "notify" || kind === "warn" || kind === "err") {
    notify(text, kind === "notify" ? "ok" : kind);
  }
}

// ——— champs : le poll / WS ne doivent pas écraser une saisie en cours ———

function resolve(elOrId) {
  return typeof elOrId === "string" ? $(elOrId) : elOrId;
}

export function isUserEditing(el) {
  if (!el) return false;
  return (
    document.activeElement === el ||
    el.dataset?.userEditing === "1" ||
    el.dataset?.userDirty === "1"
  );
}

export function markFieldDirty(elOrId) {
  const el = resolve(elOrId);
  if (!el) return;
  el.dataset.userDirty = "1";
  el.dataset.userEditing = "1";
}

export function clearFieldDirty(elOrId) {
  const el = resolve(elOrId);
  if (!el) return;
  el.dataset.userDirty = "0";
  el.dataset.userEditing = "0";
}

/** Écrit la valeur sauf si l'utilisateur édite le champ (force=true pour passer outre). */
export function setFieldValue(elOrId, value, { force = false } = {}) {
  const el = resolve(elOrId);
  if (!el) return false;
  const next = String(value);
  if (!force && isUserEditing(el)) {
    // Serveur rattrapé = on peut re-sync plus tard
    if (el.value === next) clearFieldDirty(el);
    return false;
  }
  if (el.value !== next) el.value = next;
  clearFieldDirty(el);
  return true;
}

export function watchUserEditing(...ids) {
  ids.forEach((id) => {
    const el = $(id);
    if (!el || el.dataset.editWatch === "1") return;
    el.dataset.editWatch = "1";
    el.addEventListener("focus", () => { el.dataset.userEditing = "1"; });
    el.addEventListener("pointerdown", () => { el.dataset.userEditing = "1"; });
    el.addEventListener("input", () => markFieldDirty(el));
    el.addEventListener("change", () => markFieldDirty(el));
    el.addEventListener("blur", () => {
      // Laisse finir un drag/slider ; dirty reste tant que serveur ≠ valeur locale
      setTimeout(() => { el.dataset.userEditing = "0"; }, 450);
    });
  });
}
