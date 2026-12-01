// Accès REST au serveur Flask.

export async function api(path, options = {}) {
  const ctrl = new AbortController();
  const { timeoutMs = 5000, headers, ...fetchOpts } = options;
  const timer = setTimeout(() => ctrl.abort(), timeoutMs);
  try {
    const res = await fetch(path, {
      headers: { "Content-Type": "application/json", ...(headers || {}) },
      ...fetchOpts,
      signal: ctrl.signal,
    });
    const data = await res.json().catch(() => ({}));
    if (res.status === 404 && !data.error) {
      throw new Error(`Route ${path} introuvable — le serveur n'est pas à jour, relance backend/app.py`);
    }
    if (!res.ok || data.ok === false) {
      throw new Error(data.error || res.statusText || "Erreur");
    }
    return data;
  } catch (err) {
    if (err && err.name === "AbortError") throw new Error(`Timeout API ${path}`);
    throw err;
  } finally {
    clearTimeout(timer);
  }
}

/** POST JSON (body = objet, {} par défaut). */
export function post(path, body = {}, options = {}) {
  return api(path, { method: "POST", body: JSON.stringify(body), ...options });
}

/** POST sur /api/vehicles/{id}/{action}. */
export function vehiclePost(vehicleId, action, body = {}) {
  return post(`/api/vehicles/${encodeURIComponent(vehicleId)}/${action}`, body);
}

/** Breadcrumb UI → debug.log (fire-and-forget). */
export function dbg(level, message, data = {}) {
  fetch("/api/debug/client", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ level, message, data }),
  }).catch(() => {});
}
