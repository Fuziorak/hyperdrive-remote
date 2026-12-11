"""
Hyperdrive Remote — serveur web local (Flask + WebSocket) devant le pont MQTT.

    python backend/app.py      →  http://127.0.0.1:5050   (Wi‑Fi SSID `hyperdrive` requis)

REST = commandes de l'UI ; WebSocket /ws = événements poussés par MqttBridge.
"""

from __future__ import annotations

import functools
import json
import threading
import time
from pathlib import Path
from typing import Any, Callable

from flask import Flask, jsonify, request, send_from_directory
from flask_sock import Sock

import debug_log
import race_journal
from lights import LIGHT_CHANNELS, LIGHT_EFFECTS, LIGHT_PRESETS
from mqtt_bridge import MAPPING_SPEED, MqttBridge

HOST = "127.0.0.1"
PORT = 5050
FRONTEND_DIR = Path(__file__).resolve().parent.parent / "frontend"

app = Flask(__name__, static_folder=str(FRONTEND_DIR), static_url_path="/static")
# Toujours revalider les fichiers du front (modules JS inclus) : plus besoin de « cache-bust ».
app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 0
sock = Sock(app)

orch = MqttBridge()
_ws_clients: list[Any] = []
_ws_lock = threading.Lock()

# Événements recopiés dans debug.log (la télémétrie haute fréquence est volontairement exclue).
_LOGGED_EVENTS = frozenset(
    {
        "mqttConnected", "mqttDisconnected", "mqttError", "vehicleDiscovered", "scanning",
        "assertControl", "holdChanged", "subscription", "mappingStarted", "mappingComplete",
        "mappingStopped", "mappingCleared", "mappingProgress", "mappingLapClosed",
        "mappingCelebrate", "raceSpeedsSet", "latencyResult", "raceStarted", "raceStopped",
        "mapPosition", "mapStartSegment", "mapUpdated", "courseSaved", "courseLoaded",
        "courseDeleted", "manualOverride", "intentConflict", "killswitch", "killswitchArmed", "avoidance",
    }
)
# Requêtes trop fréquentes pour être journalisées (poll UI, breadcrumbs).
_QUIET_PATHS = frozenset({"/api/state", "/api/debug/client"})


# ——— événements bridge → navigateurs ———

def _broadcast(event: dict[str, Any]) -> None:
    # Journal de course (départ/fin, traits, consignes, état voiture) → debug.log, source "race"
    race_journal.journal.on_event(event, orch)
    et = event.get("type")
    if et in _LOGGED_EVENTS:
        debug_log.info("event", f"broadcast {et}", event=event)
    elif et == "mqttOut":
        # Hold renvoie la vitesse ~3×/s : on ne journalise pas ces consignes.
        payload = event.get("payload") or {}
        if payload.get("type") != "speed":
            debug_log.info("event", "mqtt out", topic=event.get("topic"), payload=payload)
    raw = json.dumps(event, default=str)
    with _ws_lock:
        clients = list(_ws_clients)
    dead = []
    for ws in clients:
        try:
            ws.send(raw)
        except Exception:
            dead.append(ws)
    if dead:
        with _ws_lock:
            for ws in dead:
                if ws in _ws_clients:
                    _ws_clients.remove(ws)


orch.add_listener(_broadcast)


# ——— journalisation HTTP ———

def _is_logged_path(path: str) -> bool:
    if path in _QUIET_PATHS:
        return False
    if path.startswith("/static"):
        return path.endswith("/main.js")  # on voit si l'UI se charge vraiment
    return path.startswith("/api") or path == "/"


@app.before_request
def _log_request() -> None:
    if not _is_logged_path(request.path) or request.path.startswith("/static"):
        return
    body = request.get_json(silent=True) if request.method in {"POST", "PUT", "PATCH"} else None
    debug_log.info("http", f"{request.method} {request.path}", body=body, args=dict(request.args))


@app.after_request
def _log_response(resp):  # type: ignore[no-untyped-def]
    if _is_logged_path(request.path):
        debug_log.info("http", f"response {request.method} {request.path}", status=resp.status_code)
    return resp


# ——— helpers ———

def _body() -> dict[str, Any]:
    return request.get_json(silent=True) or {}


def _required(data: dict[str, Any], key: str, label: str) -> str:
    value = str(data.get(key) or "").strip()
    if not value:
        raise ValueError(f"{label} requis")
    return value


def api_errors(fn: Callable[..., Any]) -> Callable[..., Any]:
    """Toute exception d'une route API → {"ok": false, "error": ...} en HTTP 400."""

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return fn(*args, **kwargs)
        except Exception as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400

    return wrapper


def _with_track(out: dict[str, Any] | None = None) -> Any:
    """Réponse standard des routes /api/track : résultat + snapshot de la piste."""
    return jsonify({"ok": True, **(out or {}), "track": orch.track.snapshot()})


# ——— pages / état ———

@app.route("/")
def index():
    return send_from_directory(FRONTEND_DIR, "index.html")


@app.get("/api/state")
def api_state():
    return jsonify(orch.snapshot())


@app.get("/api/meta")
def api_meta():
    return jsonify(
        {
            "lightChannels": list(LIGHT_CHANNELS),
            "lightEffects": list(LIGHT_EFFECTS),
            "presets": list(LIGHT_PRESETS),
            "defaults": {
                "brokerHost": orch.host,
                "brokerPort": orch.port,
                "hostId": orch.host_id,
                "mqttUsername": orch.username,
            },
        }
    )


# ——— broker ———

@app.post("/api/broker/connect")
def api_broker_connect():
    data = _body()
    orch.configure(
        broker_host=data.get("brokerHost"),
        broker_port=int(data["brokerPort"]) if data.get("brokerPort") else None,
        host_id=data.get("hostId"),
        mqtt_username=data.get("mqttUsername"),
        mqtt_password=data.get("mqttPassword"),
    )
    # force=False par défaut : l'autoBoot ne doit pas tuer un handshake en cours.
    force = bool(data.get("force", False))

    def _snap() -> None:  # en arrière-plan : ne doit pas retarder le handshake (~3 s)
        try:
            debug_log.info("api", "broker connect: network snapshot", **debug_log.collect_network_snapshot())
        except Exception as exc:
            debug_log.exception("api", "network snapshot failed", exc)

    try:
        threading.Thread(target=_snap, name="net-snap", daemon=True).start()
        reachable = orch.broker_reachable()
        orch.connect_broker(force=force)
        debug_log.info("api", "broker connect requested", reachable=reachable, force=force)
        return jsonify({"ok": True, "state": orch.snapshot(), "brokerReachable": reachable})
    except Exception as exc:
        debug_log.exception("api", "broker connect failed", exc)
        return jsonify({"ok": False, "error": str(exc)}), 500


@app.get("/api/broker/ping")
def api_broker_ping():
    return jsonify(
        {
            "ok": True,
            "reachable": orch.broker_reachable(),
            "broker": f"{orch.host}:{orch.port}",
            "mqttConnected": orch.is_connected,
        }
    )


@app.post("/api/broker/disconnect")
def api_broker_disconnect():
    orch.disconnect_broker()
    return jsonify({"ok": True, "state": orch.snapshot()})


@app.post("/api/discover")
@api_errors
def api_discover():
    orch.discover(bool(_body().get("enable", True)))
    return jsonify({"ok": True})


# ——— véhicules ———

@app.post("/api/vehicles/manual")
@api_errors
def api_manual_vehicle():
    data = _body()
    orch.register_vehicle_manual(str(data.get("vehicleId") or ""), model=data.get("model"))
    return jsonify({"ok": True, "state": orch.snapshot()})


@app.post("/api/vehicles/<vehicle_id>/connect")
@api_errors
def api_connect(vehicle_id: str):
    orch.connect_vehicle(vehicle_id, enable=bool(_body().get("enable", True)))
    return jsonify({"ok": True})


@app.post("/api/vehicles/<vehicle_id>/speed")
@api_errors
def api_speed(vehicle_id: str):
    data = _body()
    # Commande cockpit = priorité sur l'automatisme course/mapping
    orch.set_speed(
        vehicle_id,
        velocity=int(data.get("velocity", 0)),
        acceleration=int(data.get("acceleration", 1000)),
        manual=True,
    )
    return _with_track()


@app.post("/api/vehicles/<vehicle_id>/lane")
@api_errors
def api_lane(vehicle_id: str):
    data = _body()
    orch.set_lane(
        vehicle_id,
        offset=float(data.get("offset", 0)),
        velocity=int(data.get("velocity", 500)),
        acceleration=int(data.get("acceleration", 800)),
        offset_from_center=data.get("offsetFromCenter"),
        manual=True,
    )
    return _with_track()


@app.post("/api/vehicles/<vehicle_id>/cancel-lane")
@api_errors
def api_cancel_lane(vehicle_id: str):
    orch.cancel_lane(vehicle_id)
    return jsonify({"ok": True})


@app.post("/api/vehicles/<vehicle_id>/lights")
@api_errors
def api_lights(vehicle_id: str):
    data = _body()
    if data.get("preset"):
        orch.apply_light_preset(vehicle_id, data["preset"])
    else:
        orch.set_lights(vehicle_id, data.get("lights") or data)
    return jsonify({"ok": True})


@app.post("/api/vehicles/<vehicle_id>/panic")
@api_errors
def api_panic(vehicle_id: str):
    orch.panic_stop(vehicle_id)
    return _with_track()


@app.post("/api/killswitch")
@api_errors
def api_killswitch():
    """STOP ALL événementiel : publie l'événement panic sur le broker (voir mqtt_bridge)."""
    return _with_track(orch.killswitch(str(_body().get("source") or "ui")))


@app.post("/api/vehicles/<vehicle_id>/assert")
@api_errors
def api_assert(vehicle_id: str):
    """Renvoie les consignes mémorisées pour reprendre la main sur le broker partagé."""
    return jsonify({"ok": True, "applied": orch.assert_control(vehicle_id)})


@app.post("/api/vehicles/<vehicle_id>/hold")
@api_errors
def api_hold(vehicle_id: str):
    data = _body()
    if data.get("hz") is not None:
        orch.set_hold_hz(float(data["hz"]))
    orch.set_hold(vehicle_id, enabled=bool(data.get("enable", False)))
    return jsonify({"ok": True, "state": orch.snapshot()})


@app.post("/api/hold/hz")
@api_errors
def api_hold_hz():
    out = orch.set_hold_hz(float(_body().get("hz", 3)))
    return jsonify({**out, "state": orch.snapshot()})


# ——— piste : latence / mapping / réglages ———

@app.post("/api/track/latency")
@api_errors
def api_track_latency():
    data = _body()
    out = orch.start_latency_test(
        _required(data, "vehicleId", "vehicleId"),
        max_speed=int(data.get("maxSpeed", 1000)),
        accel=int(data.get("accel", 2000)),
    )
    return _with_track(out)


@app.post("/api/track/mapping/start")
@api_errors
def api_track_mapping_start():
    data = _body()
    part_count = data.get("partCount")
    out = orch.start_mapping(
        _required(data, "vehicleId", "vehicleId"),
        cruise_speed=int(data.get("cruiseSpeed", MAPPING_SPEED)),
        part_count=int(part_count) if part_count is not None else None,
    )
    return _with_track(out)


@app.post("/api/track/mapping/stop")
@api_errors
def api_track_mapping_stop():
    return _with_track(orch.stop_mapping(finalize=bool(_body().get("finalize", False))))


@app.post("/api/track/start-segment")
@api_errors
def api_track_start_segment():
    return _with_track(orch.track.set_start_segment(int(_body().get("index", 0))))


@app.post("/api/track/segment-speed")
@api_errors
def api_track_segment_speed():
    data = _body()
    return _with_track(
        orch.track.set_segment_speed(int(data.get("index", 0)), int(data.get("maxSpeed", 700)))
    )


@app.post("/api/track/segment-turn")
@api_errors
def api_track_segment_turn():
    """Correction manuelle d'un bout : {"index", "turn": "straight"|"left"|"right"|"auto"}."""
    data = _body()
    turn = data.get("turn")
    return _with_track(
        orch.track.set_segment_turn(int(data.get("index", 0)), None if turn in (None, "auto") else str(turn))
    )


@app.post("/api/track/segment-obstacle")
@api_errors
def api_track_segment_obstacle():
    """Obstacle au milieu d'un bout : {"index", "side": "left"|"right"|"none"}."""
    data = _body()
    side = data.get("side")
    return _with_track(
        orch.track.set_segment_obstacle(
            int(data.get("index", 0)), None if side in (None, "none", "") else str(side)
        )
    )


@app.post("/api/track/part-count")
@api_errors
def api_track_part_count():
    return _with_track(orch.track.set_part_count(int(_body().get("partCount", 0))))


@app.post("/api/track/rebuild")
@api_errors
def api_track_rebuild():
    return _with_track(orch.track.rebuild_geometry())


@app.post("/api/track/race/settings")
@api_errors
def api_track_race_settings():
    """Vitesses de course 0–1000 (droits / bout avant virage / virages) + nb de bouts freinés.

    Seuls les champs présents sont modifiés.
    """
    data = _body()

    def opt_int(key: str) -> int | None:
        return int(data[key]) if data.get(key) is not None else None

    return _with_track(
        orch.track.set_race_speeds(
            straight_max=opt_int("straightMaxSpeed"),
            turn_speed=opt_int("turnSpeed"),
            preturn_speed=opt_int("preturnSpeed"),
            lookahead=opt_int("lookaheadSegments"),
        )
    )


# ——— course auto ———

@app.post("/api/track/race/start")
@api_errors
def api_track_race_start():
    return _with_track(orch.start_mapped_race(_required(_body(), "vehicleId", "vehicleId")))


@app.post("/api/track/race/stop")
@api_errors
def api_track_race_stop():
    return _with_track(orch.stop_mapped_race())


# ——— bibliothèque de courses ———

@app.get("/api/track/courses")
def api_track_courses():
    return _with_track({"courses": orch.track.list_courses()})


@app.post("/api/track/courses/save")
@api_errors
def api_track_courses_save():
    return _with_track(orch.track.save_course(_required(_body(), "name", "Nom de course")))


@app.post("/api/track/courses/load")
@api_errors
def api_track_courses_load():
    return _with_track(orch.track.load_course(_required(_body(), "name", "Nom de course")))


@app.post("/api/track/courses/delete")
@api_errors
def api_track_courses_delete():
    return _with_track(orch.track.delete_course(_required(_body(), "name", "Nom de course")))


# ——— debug ———

@app.get("/api/debug/info")
def api_debug_info():
    path = debug_log.log_path()
    return jsonify(
        {
            "ok": True,
            "logFile": str(path),
            "exists": path.exists(),
            "size": path.stat().st_size if path.exists() else 0,
        }
    )


@app.post("/api/debug/client")
def api_debug_client():
    data = _body()
    level = str(data.get("level") or "INFO").upper()
    message = str(data.get("message") or "ui event")
    payload = data.get("data") if isinstance(data.get("data"), dict) else {"data": data.get("data")}
    debug_log.write(level, "ui", message, **(payload or {}))
    return jsonify({"ok": True})


@app.post("/api/debug/clear")
def api_debug_clear():
    debug_log.clear()
    debug_log.session_banner({"callerId": orch.caller_id, "note": "log cleared by user"})
    return jsonify({"ok": True, "logFile": str(debug_log.log_path())})


@app.post("/api/debug/snapshot")
def api_debug_snapshot():
    net = debug_log.collect_network_snapshot()
    debug_log.info("api", "manual network snapshot", **net)
    return jsonify({"ok": True, "snapshot": net, "logFile": str(debug_log.log_path())})


# ——— WebSocket ———

@sock.route("/ws")
def ws_events(ws):
    with _ws_lock:
        _ws_clients.append(ws)
        count = len(_ws_clients)
    debug_log.info("ws", "client connected", clients=count)
    try:
        ws.send(json.dumps({"type": "hello", "state": orch.snapshot()}, default=str))
        # Les commandes passent par REST : on garde juste la socket ouverte.
        while ws.receive() is not None:
            pass
    finally:
        with _ws_lock:
            if ws in _ws_clients:
                _ws_clients.remove(ws)
            remaining = len(_ws_clients)
        debug_log.info("ws", "client disconnected", clients=remaining)


# ——— démarrage ———

def _warmup_lab_connection() -> None:
    """Connexion MQTT au démarrage ; discover est aussi envoyé par le bridge à chaque on_connect."""

    def _run() -> None:
        time.sleep(0.4)
        try:
            debug_log.info("warmup", "starting MQTT warmup (+ discover on Anki/Hosts/U/I)")
            orch.connect_broker(force=True)
            for _ in range(40):
                time.sleep(0.25)
                if orch.is_connected:
                    # Renvoyé ici pour être sûr que l'host du lab lance le scan.
                    orch.discover(True)
                    msg = (
                        f"Auto MQTT OK ({orch.host}) · "
                        f"discover → Anki/Hosts/U/I/{orch.caller_id} · caller={orch.caller_id}"
                    )
                    print(msg)
                    debug_log.info("warmup", msg)
                    return
            print("Auto MQTT: broker not reachable yet (join Wi-Fi hyperdrive).")
            debug_log.warn("warmup", "MQTT not connected after warmup window")
        except Exception as exc:
            print(f"Auto MQTT warmup skipped: {exc}")
            debug_log.exception("warmup", "warmup failed", exc)

    threading.Thread(target=_run, name="mqtt-warmup", daemon=True).start()


if __name__ == "__main__":
    debug_log.session_banner({"callerId": orch.caller_id, "broker": f"{orch.host}:{orch.port}"})
    print(f"Hyperdrive Remote -> http://{HOST}:{PORT}")
    print(f"Caller ID (auto) = {orch.caller_id}")
    print(f"Debug log = {debug_log.log_path()}")
    print("Join Wi-Fi SSID 'hyperdrive' to reach the lab broker.")
    _warmup_lab_connection()
    app.run(host=HOST, port=PORT, debug=False, use_reloader=False, threaded=True)
