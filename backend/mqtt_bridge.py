"""
Pont MQTT ↔ application (seul orchestrateur actif) — mêmes réglages que MQTT Explorer.

- Connexion / reconnexion au broker du lab (backoff + watchdog).
- Intents publiés sur Anki/Hosts/U/... et Anki/Vehicles/U/{id}/I/{callerId}.
- Événements MQTT entrants → état véhicules + TrackController (mapping / course).
- Hold : republication périodique des consignes (broker partagé).
- Détection des intents d'autres clients sur nos voitures (conflits).
- Killswitch événementiel : chaque voiture commandée est abonnée (speedSubscription) au topic
  RemoteControl/<ns>/E/vehicles/panic/# ; un seul événement sur ce topic l'arrête, quel que
  soit l'émetteur (bouton STOP ALL, tools/killswitch.py, Last Will du broker si app.py meurt).
- Évitement d'obstacles en course : changement de voie avant un bout marqué obstacle,
  retour au centre en entrant dans le bout suivant.
"""

from __future__ import annotations

import json
import os
import socket
import threading
import time
import uuid
from typing import Any, Callable

import paho.mqtt.client as mqtt

import debug_log
import lights as lights_lib
from track_map import TrackController

Listener = Callable[[dict[str, Any]], None]

DEFAULT_HOST = "10.42.0.1"
DEFAULT_PORT = 1883
DEFAULT_USER = "Your_mom"
DEFAULT_PASSWORD = ""  # set in UI if MQTT Explorer uses one
# Lab host id observed on broker: Anki/Hosts/U/hyperdrive/...
DEFAULT_HOST_ID = "hyperdrive"
# Hold : republication périodique (broker partagé). Défaut 3 Hz (1–10 Hz).
_HOLD_DEFAULT_HZ = 3.0
_HOLD_MIN_HZ = 1.0
_HOLD_MAX_HZ = 10.0
# Conflits d'intents externes : alerte expire après N secondes sans nouveau conflit.
_CONFLICT_TTL_S = 4.0
# ——— Killswitch (cours : RemoteControl/+/E/vehicles/panic/# + speedSubscription) ———
# Espace de noms stable (pas le callerId aléatoire) pour qu'un killswitch externe le connaisse.
KILLSWITCH_NS = os.environ.get("HYPERDRIVE_KILLSWITCH_NS", "hyperdrive-remote")
KILLSWITCH_TOPIC = f"RemoteControl/{KILLSWITCH_NS}/E/vehicles/panic"
KILLSWITCH_FILTER = f"{KILLSWITCH_TOPIC}/#"  # « # » couvre aussi le topic parent
# Message au format de l'intent « speed » (le host l'applique tel quel à chaque voiture abonnée).
KILLSWITCH_MESSAGE = {"type": "speed", "payload": {"velocity": 0, "acceleration": 2000}}
_KILLSWITCH_ECHO_S = 1.5
# Vitesse de mapping (plafond appliqué même si le client demande plus).
MAPPING_SPEED = 500
# ——— Évitement d'obstacles ———
AVOID_LANE_OFFSET = 68.0  # voie extrême (mêmes valeurs que le cockpit : −68 gauche … +68 droite)
AVOID_LANE_ACCEL = 1000
_LANE_SHIFT_MAX = 100.0  # bornes du champ offset de l'intent lane (README du cours)
# Feux : republication Hold moins fréquente que la vitesse (évite spam LED).
_HOLD_LIGHTS_EVERY_N = 6


def mqtt_rc_ok(reason_code: Any) -> bool:
    """True quand le ReasonCode paho 2.x (CONNACK / disconnect) signifie succès."""
    if reason_code is None:
        return False
    if hasattr(reason_code, "is_failure"):
        try:
            return not bool(reason_code.is_failure)
        except Exception:
            pass
    try:
        return int(reason_code) == 0
    except (TypeError, ValueError):
        return str(reason_code).lower() in {"0", "success", "normal disconnection"}


class MqttBridge:
    def __init__(
        self,
        host: str = DEFAULT_HOST,
        port: int = DEFAULT_PORT,
        username: str = DEFAULT_USER,
        password: str = DEFAULT_PASSWORD,
        host_id: str = DEFAULT_HOST_ID,
        caller_id: str | None = None,
    ) -> None:
        self.host = host
        self.port = port
        self.username = username
        self.password = password
        self.host_id = host_id
        self.caller_id = caller_id or f"rc-{uuid.uuid4().hex[:8]}"

        self._client: mqtt.Client | None = None
        self._lock = threading.RLock()
        self._connected = False
        self._listeners: list[Listener] = []
        self._vehicles: dict[str, dict[str, Any]] = {}
        self._scanning = False
        self._desired: dict[str, dict[str, Any]] = {}
        self._hold_enabled: dict[str, bool] = {}
        self._hold_hz: float = _HOLD_DEFAULT_HZ
        self._hold_stats: dict[str, dict[str, Any]] = {}
        self._hold_tick: int = 0
        self._hold_stop = threading.Event()
        self._hold_thread: threading.Thread | None = None
        self._subscribed_vehicles: set[str] = set()
        self._base_topics: list[str] = []
        self._reconnect_lock = threading.Lock()
        self._announced: set[str] = set()
        self._watchdog_stop = threading.Event()
        self._watchdog_thread: threading.Thread | None = None
        self._want_connected = False
        self._connecting = False
        self._connect_started_at = 0.0
        self._reconnect_failures = 0
        self._reconnect_pending = False
        self._conflicts: dict[str, dict[str, Any]] = {}
        # Topics véhicule déjà vus (journalisés une fois avec un exemple de payload)
        self._seen_vehicle_topics: set[str] = set()
        self.track = TrackController(self._emit)
        self._race_last_cmd_speed: int | None = None
        self._race_light_mode: str | None = None
        self._map_strobe_timer: threading.Timer | None = None
        # Killswitch : voitures abonnées au topic panic (par session MQTT) + confirmation host
        self._killswitch_armed: set[str] = set()
        self._killswitch_confirmed: set[str] = set()
        self._killswitch_last: float = 0.0
        # Évitement : voie actuellement demandée par la course (None = pas encore imposée)
        self._race_lane_offset: float | None = None
        self._start_watchdog()

    # ----- public API used by app.py -----

    def add_listener(self, listener: Listener) -> None:
        self._listeners.append(listener)

    @property
    def is_connected(self) -> bool:
        return self._connected

    def configure(
        self,
        broker_host: str | None = None,
        broker_port: int | None = None,
        host_id: str | None = None,
        mqtt_username: str | None = None,
        mqtt_password: str | None = None,
    ) -> None:
        if broker_host:
            self.host = broker_host
        if broker_port:
            self.port = int(broker_port)
        if host_id:
            self.host_id = host_id
        if mqtt_username is not None:
            self.username = mqtt_username
        if mqtt_password is not None:
            self.password = mqtt_password

    def broker_reachable(self, timeout_s: float = 0.8) -> bool:
        try:
            with socket.create_connection((self.host, self.port), timeout=timeout_s):
                return True
        except OSError as exc:
            debug_log.warn("mqtt", "TCP probe failed", error=f"{type(exc).__name__}: {exc}")
            return False

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            now = time.time()
            conflicts = {
                vid: dict(c)
                for vid, c in self._conflicts.items()
                if now - float(c.get("ts") or 0) <= _CONFLICT_TTL_S
            }
            return {
                "mqttConnected": self._connected,
                "broker": f"{self.host}:{self.port}",
                "callerId": self.caller_id,
                "hostId": self.host_id,
                "mqttUsername": self.username,
                "hasMqttPassword": bool(self.password),
                "scanning": self._scanning,
                "hold": dict(self._hold_enabled),
                "holdHz": self._hold_hz,
                "holdStats": {k: dict(v) for k, v in self._hold_stats.items()},
                "conflicts": conflicts,
                "desired": {k: dict(v) for k, v in self._desired.items()},
                "vehicles": dict(self._vehicles),
                "killswitch": {
                    "topic": KILLSWITCH_TOPIC,
                    "filter": KILLSWITCH_FILTER,
                    "armed": sorted(self._killswitch_armed),
                    "confirmed": sorted(self._killswitch_confirmed),
                },
                "track": self.track.snapshot(),
            }

    def connect_broker(self, force: bool = False) -> dict[str, Any]:
        """
        Same auth/path as tools/test_mqtt.py (validated on lab Wi‑Fi).
        Avoid killing an in-flight handshake — that caused phantom 'disconnected' UI.
        """
        self._want_connected = True
        with self._lock:
            if self._connected and not force:
                debug_log.info("mqtt", "already connected")
                return {"ok": True, "already": True}
            age = time.time() - self._connect_started_at if self._connect_started_at else 999
            if self._connecting and age < 20 and not force:
                debug_log.info("mqtt", "connect already in progress", ageS=round(age, 1))
                return {"ok": True, "in_progress": True}
            if self._client is not None and self._connecting and age < 20 and force:
                debug_log.info("mqtt", "force ignored — handshake still young", ageS=round(age, 1))
                return {"ok": True, "in_progress": True}
            to_drop = None
            if self._client is not None:
                debug_log.warn("mqtt", "dropping MQTT client before new connect")
                to_drop = self._detach_client_unlocked()
            self._connecting = True
            self._connect_started_at = time.time()

        # Never loop_stop/disconnect under _lock — that blocked /api/state & UI boot.
        self._close_client(to_drop)

        threading.Thread(
            target=self._connect_sync,
            name="mqtt-connect",
            daemon=True,
        ).start()
        return {"ok": True, "started": True}

    def disconnect_broker(self) -> None:
        self._want_connected = False
        with self._lock:
            to_drop = self._detach_client_unlocked()
        self._close_client(to_drop)
        self._emit({"type": "mqttDisconnected", "reason": "client disconnect"})

    def _schedule_reconnect(self, delay_s: float | None = None) -> None:
        """Recreate client after drop — single flight + exponential backoff when TCP is down."""
        with self._reconnect_lock:
            if self._reconnect_pending:
                return
            self._reconnect_pending = True
            failures = self._reconnect_failures
        if delay_s is None:
            # 2, 4, 8, 16, 30s — stops hammering the broker after Unspecified error.
            delay_s = min(30.0, 2.0 * (2 ** min(failures, 4)))

        def _later() -> None:
            again = False
            try:
                time.sleep(delay_s)
                if not self._want_connected or self._connected:
                    return
                if not self.broker_reachable(timeout_s=1.5):
                    self._reconnect_failures += 1
                    debug_log.warn(
                        "mqtt",
                        "reconnect deferred — broker TCP down",
                        failures=self._reconnect_failures,
                        nextDelayS=min(30.0, 2.0 * (2 ** min(self._reconnect_failures, 4))),
                    )
                    again = True
                    return
                debug_log.info(
                    "mqtt",
                    "scheduled reconnect after drop",
                    failures=self._reconnect_failures,
                    delayS=delay_s,
                )
                self.connect_broker(force=True)
            finally:
                with self._reconnect_lock:
                    self._reconnect_pending = False
                if again and self._want_connected and not self._connected:
                    self._schedule_reconnect()

        threading.Thread(target=_later, name="mqtt-reconnect", daemon=True).start()

    def _start_watchdog(self) -> None:
        if self._watchdog_thread and self._watchdog_thread.is_alive():
            return

        def _loop() -> None:
            while not self._watchdog_stop.wait(10.0):
                if not self._want_connected or self._connected or self._connecting:
                    continue
                with self._reconnect_lock:
                    if self._reconnect_pending or self._connected or self._connecting:
                        continue
                if not self.broker_reachable(timeout_s=1.2):
                    continue
                debug_log.warn("mqtt", "watchdog: TCP OK, MQTT down — reconnect")
                self._schedule_reconnect(0.5)

        self._watchdog_thread = threading.Thread(target=_loop, name="mqtt-watchdog", daemon=True)
        self._watchdog_thread.start()

    def discover(self, enable: bool = True) -> None:
        """Publish HostIntent discover on Anki/Hosts/U/I/{callerID} (lab network scan)."""
        self._scanning = enable
        intent = {"type": "discover", "payload": {"value": bool(enable)}}
        # Global host intent — required to start BLE discovery on the lab hosts.
        # Topic shape from Hyperdrive API: Anki/Hosts/U/I/{callerID}
        topics = [
            f"Anki/Hosts/U/I/{self.caller_id}",
            f"Anki/Hosts/U/{self.host_id}/I/{self.caller_id}",
        ]
        for topic in topics:
            self._publish(topic, intent)
            debug_log.info("mqtt", "discover intent published", topic=topic, payload=intent)
        self._emit({"type": "scanning", "value": bool(enable)})

    def register_vehicle_manual(self, vehicle_id: str, model: str | None = None) -> None:
        vehicle_id = vehicle_id.strip()
        if not vehicle_id:
            raise ValueError("vehicle_id required")
        with self._lock:
            self._vehicles[vehicle_id] = {
                "id": vehicle_id,
                "model": model or "manual",
                "rssi": None,
                "connected": False,
                "status": "manual",
                "onTrack": None,
                "batteryLevel": None,
                "charging": None,
                "speed": None,
                "lastSeen": time.time(),
            }
        self._subscribe_vehicle(vehicle_id)
        self._emit({"type": "vehicleDiscovered", "vehicleId": vehicle_id, "model": model or "manual"})

    def _publish_vehicle(self, vehicle_id: str, intent_type: str, payload: dict[str, Any]) -> None:
        """VehicleIntent sur Anki/Vehicles/U/{id}/I/{callerId}."""
        # Toute voiture qu'on commande est d'abord branchée sur le killswitch.
        self._arm_killswitch(vehicle_id)
        self._publish(
            f"Anki/Vehicles/U/{vehicle_id}/I/{self.caller_id}",
            {"type": intent_type, "payload": payload},
        )

    def connect_vehicle(self, vehicle_id: str, enable: bool = True) -> None:
        self._subscribe_vehicle(vehicle_id)
        self._remember(vehicle_id, connect=bool(enable))
        self._publish_vehicle(vehicle_id, "connect", {"value": enable})

    def set_speed(
        self,
        vehicle_id: str,
        velocity: int,
        acceleration: int = 1000,
        *,
        manual: bool = False,
    ) -> None:
        """Send speed once. Regular republish only if hold checkbox is enabled for this car.

        manual=True (cockpit / STOP) coupe course map, mapping et latence pour ce véhicule.
        """
        if manual:
            yielded = self.track.yield_to_manual(vehicle_id)
            if "race" in (yielded.get("stopped") or []):
                self._race_last_cmd_speed = None
                self._race_light_mode = None
        self._remember(vehicle_id, velocity=velocity, acceleration=acceleration)
        self._publish_speed(vehicle_id, int(velocity), int(acceleration))
        # STOP / vitesse 0 → couper la republication si elle était active.
        if int(velocity) <= 0 and self._hold_enabled.get(vehicle_id):
            self.set_hold(vehicle_id, False)

    def _set_race_lights(self, vehicle_id: str, mode: str) -> None:
        """Feux course : Queue flash uniquement au frein ; strobe sans arrière à l'accélération."""
        mode_l = (mode or "").lower()
        if mode_l not in {"tailflash", "strobe", "off"}:
            return
        if self._race_light_mode == mode_l:
            return
        self._race_light_mode = mode_l
        try:
            if mode_l == "tailflash":
                # Freinage : uniquement les feux arrière (queue flash)
                self.apply_light_preset(vehicle_id, "tailflash")
            elif mode_l == "strobe":
                # Accélération : strobe sans queue / couleur frein
                self.set_lights(vehicle_id, lights_lib.strobe_without_tail())
            else:
                self.apply_light_preset(vehicle_id, "off")
            self._emit(
                {
                    "type": "raceLights",
                    "vehicleId": vehicle_id,
                    "preset": "tailFlash" if mode_l == "tailflash" else mode_l,
                }
            )
        except Exception as exc:
            debug_log.warn("mqtt", "race lights failed", error=str(exc), preset=mode_l)

    def _race_lights_for_speed_change(self, vehicle_id: str, new_speed: int) -> None:
        prev = self._race_last_cmd_speed
        self._race_last_cmd_speed = int(new_speed)
        if prev is None:
            # Départ course : si on part vite → strobe, sinon feux frein discrets
            if int(new_speed) >= 400:
                self._set_race_lights(vehicle_id, "strobe")
            elif int(new_speed) > 0:
                self._set_race_lights(vehicle_id, "tailflash")
            return
        if int(new_speed) > int(prev) + 15:
            self._set_race_lights(vehicle_id, "strobe")
        elif int(new_speed) < int(prev) - 15:
            self._set_race_lights(vehicle_id, "tailflash")

    def _apply_race_plan(self, vehicle_id: str, plan: dict[str, Any] | None) -> None:
        """Applique la vitesse d'entrée du bout (profil précalculé par TrackController)."""
        if not plan:
            return
        entry = int(plan.get("entrySpeed") or 0)
        prev = self._race_last_cmd_speed
        # Décélération franche (avant virage), accélération franche (droit), sinon maintien.
        if prev is not None and entry < int(prev) - 15:
            accel = 2000
        elif prev is not None and entry > int(prev) + 15:
            accel = 1600 if plan.get("isStraight") else 1000
        else:
            accel = 1400
        self.set_speed(vehicle_id, entry, accel, manual=False)
        self._race_lights_for_speed_change(vehicle_id, entry)

    def _publish_speed(self, vehicle_id: str, velocity: int, acceleration: int) -> None:
        self._publish_vehicle(
            vehicle_id, "speed", {"velocity": int(velocity), "acceleration": int(acceleration)}
        )

    def set_lane(
        self,
        vehicle_id: str,
        offset: float,
        velocity: int = 300,
        acceleration: int = 800,
        offset_from_center: float | None = None,
        *,
        manual: bool = False,
    ) -> None:
        if manual:
            self.track.yield_to_manual(vehicle_id)
        payload: dict[str, Any] = {
            "velocity": int(velocity),
            "acceleration": int(acceleration),
            "offset": float(offset),
        }
        if offset_from_center is not None:
            payload["offsetFromCenter"] = float(offset_from_center)
        self._remember(vehicle_id, lane=payload)
        self._publish_vehicle(vehicle_id, "lane", payload)

    def cancel_lane(self, vehicle_id: str) -> None:
        self._publish_vehicle(vehicle_id, "cancelLane", {"value": True})

    def set_lights(self, vehicle_id: str, lights: dict[str, Any]) -> None:
        self._remember(vehicle_id, lights=lights)
        self._publish_vehicle(vehicle_id, "lights", lights)

    def apply_light_preset(self, vehicle_id: str, preset: str) -> None:
        self.set_lights(vehicle_id, lights_lib.preset_lights(preset))
        self._remember(vehicle_id, lightPreset=preset)

    def panic_stop(self, vehicle_id: str) -> None:
        # STOP = priorité absolue : coupe automation et Hold
        if self._hold_enabled.get(vehicle_id):
            self.set_hold(vehicle_id, False)
        self.set_speed(vehicle_id, 0, 2000, manual=True)

    # ----- killswitch -----

    def _arm_killswitch(self, vehicle_id: str) -> None:
        """Abonne la voiture (côté host) au topic panic : speedSubscription dynamique."""
        if vehicle_id in self._killswitch_armed or not self._connected:
            return
        self._killswitch_armed.add(vehicle_id)
        self._publish(
            f"Anki/Vehicles/U/{vehicle_id}/I/{self.caller_id}",
            {"type": "speedSubscription", "payload": {"topic": KILLSWITCH_FILTER, "subscribe": True}},
        )
        debug_log.info("mqtt", "killswitch armé", vehicleId=vehicle_id, topic=KILLSWITCH_FILTER)

    def killswitch(self, source: str = "ui") -> dict[str, Any]:
        """Publie l'événement panic (le host arrête toutes les voitures abonnées), puis applique
        l'arrêt localement sans attendre l'écho du broker."""
        published = True
        try:
            self._publish(f"{KILLSWITCH_TOPIC}/{source}", KILLSWITCH_MESSAGE)
        except Exception as exc:
            published = False
            debug_log.warn("mqtt", "killswitch publish failed", error=str(exc))
        stopped = self._on_killswitch(source, local=True)
        return {"ok": True, "published": published, "topic": f"{KILLSWITCH_TOPIC}/{source}", "vehicles": stopped}

    def _on_killswitch(self, source: str, *, local: bool = False) -> list[str]:
        """Réaction d'app.py à l'événement panic : coupe course / mapping / Hold et renvoie
        vitesse 0 en direct (secours si l'abonnement côté host n'est pas actif)."""
        now = time.time()
        if not local and now - self._killswitch_last < _KILLSWITCH_ECHO_S:
            return []  # écho de notre propre publication
        self._killswitch_last = now
        if self.track.race_active:
            self.track.stop_race()
        if self.track.mapping:
            self.track.stop_mapping(finalize=False)
        self.track.latency_active = False
        self._race_last_cmd_speed = None
        self._race_light_mode = None
        self._race_lane_offset = None
        self._cancel_map_strobe()
        vehicles = sorted(set(self._desired) | self._killswitch_armed)
        for vid in vehicles:
            if self._hold_enabled.get(vid):
                self.set_hold(vid, False)
            self._remember(vid, velocity=0, acceleration=2000)
            try:
                self._publish_speed(vid, 0, 2000)
            except Exception:
                pass
        debug_log.warn("mqtt", "KILLSWITCH", origin=source, vehicles=vehicles)
        self._emit({"type": "killswitch", "source": source, "vehicles": vehicles})
        return vehicles

    def start_latency_test(self, vehicle_id: str, max_speed: int = 1000, accel: int = 2000) -> dict[str, Any]:
        self._subscribe_vehicle(vehicle_id)
        self.track.start_latency_test(vehicle_id)
        self.set_speed(vehicle_id, max_speed, accel)
        return {"ok": True, "vehicleId": vehicle_id}

    def start_mapping(
        self,
        vehicle_id: str,
        cruise_speed: int = MAPPING_SPEED,
        part_count: int | None = None,
    ) -> dict[str, Any]:
        self._subscribe_vehicle(vehicle_id)
        self._cancel_map_strobe()
        # Tracking d'abord ; set_speed en manual=False pour ne pas couper le mapping.
        out = self.track.start_mapping(vehicle_id, part_count=part_count)
        spd = max(0, min(MAPPING_SPEED, int(cruise_speed)))
        speed_ok = True
        speed_error = None
        try:
            self.set_speed(vehicle_id, spd, 1000, manual=False)
        except Exception as exc:
            # Le mapping doit quand même démarrer même si le publish échoue un instant
            speed_ok = False
            speed_error = str(exc)
            debug_log.warn("mqtt", "mapping speed publish failed", error=speed_error, vehicleId=vehicle_id)
        return {**out, "speed": spd, "speedOk": speed_ok, "speedError": speed_error}

    def stop_mapping(self, finalize: bool = False) -> dict[str, Any]:
        vid = self.track.mapping_vehicle
        out = self.track.stop_mapping(finalize=finalize)
        if vid:
            try:
                # STOP physique sans ré-effacer via yield (déjà clear côté track)
                self._remember(vid, velocity=0, acceleration=2000)
                self._publish_speed(vid, 0, 2000)
                if self._hold_enabled.get(vid):
                    self.set_hold(vid, False)
            except Exception:
                pass
        return out

    def _cancel_map_strobe(self) -> None:
        timer = self._map_strobe_timer
        self._map_strobe_timer = None
        if timer is not None:
            try:
                timer.cancel()
            except Exception:
                pass

    def _on_mapping_complete(self, vehicle_id: str) -> None:
        """Stop net + strobe toutes les lumières pendant 5 s à la fin des 2 tours."""
        vid = str(vehicle_id or "").strip()
        if not vid:
            return
        try:
            self._remember(vid, velocity=0, acceleration=2000)
            self._publish_speed(vid, 0, 2000)
            if self._hold_enabled.get(vid):
                self.set_hold(vid, False)
        except Exception as exc:
            debug_log.warn("mqtt", "mapping complete stop failed", error=str(exc), vehicleId=vid)
        try:
            self.apply_light_preset(vid, "strobe")
        except Exception as exc:
            debug_log.warn("mqtt", "mapping strobe failed", error=str(exc), vehicleId=vid)
        self._cancel_map_strobe()

        def _lights_off() -> None:
            self._map_strobe_timer = None
            try:
                # Ne pas écraser si une course a démarré entre-temps
                if self.track.race_active and (self.track.race_vehicle or "").upper() == vid.upper():
                    return
                self.apply_light_preset(vid, "off")
            except Exception:
                pass

        timer = threading.Timer(5.0, _lights_off)
        timer.daemon = True
        self._map_strobe_timer = timer
        timer.start()
        self._emit(
            {
                "type": "mappingCelebrate",
                "vehicleId": vid,
                "lights": "strobe",
                "durationSec": 5,
            }
        )

    def start_mapped_race(self, vehicle_id: str) -> dict[str, Any]:
        self._subscribe_vehicle(vehicle_id)
        self._race_last_cmd_speed = None
        self._race_light_mode = None
        self._race_lane_offset = 0.0  # la voie de départ sert de « centre »
        out = self.track.start_race(vehicle_id)
        self._apply_race_plan(vehicle_id, out.get("plan") or self.track.race_speed_plan())
        self._apply_avoidance(vehicle_id)
        return out

    def _apply_avoidance(self, vehicle_id: str) -> None:
        """Obstacle sur le bout courant ou le suivant → voie extrême du côté opposé.
        Une fois l'obstacle passé (entrée dans le bout suivant), retour au centre.

        Le host prend `offsetFromCenter` (défaut 0) comme position actuelle de la voiture :
        demander « offset 0 » sans le préciser ne la fait donc pas bouger. On envoie chaque
        changement comme un déplacement depuis la position actuelle (offsetFromCenter = 0,
        offset = cible − position), ce qui marche que `offset` soit absolu ou relatif."""
        plan = self.track.avoidance_plan()
        if plan:
            target = AVOID_LANE_OFFSET if plan["targetSide"] == "right" else -AVOID_LANE_OFFSET
            event = {**plan, "action": "avoid"}
        elif self._race_lane_offset not in (None, 0.0):
            # Plus d'obstacle devant : l'évitement est terminé → retour à la voie de départ.
            target = 0.0
            event = {"action": "center"}
        else:
            return
        current = self._race_lane_offset or 0.0
        if current == target:
            return
        shift = max(-_LANE_SHIFT_MAX, min(_LANE_SHIFT_MAX, target - current))
        self._race_lane_offset = current + shift
        # Même convention que le cockpit : velocity = vitesse actuelle de la voiture.
        cfg = self._desired.get(vehicle_id) or {}
        velocity = int(self._race_last_cmd_speed or cfg.get("velocity") or 300)
        self.set_lane(
            vehicle_id,
            offset=shift,
            velocity=max(100, velocity),
            acceleration=AVOID_LANE_ACCEL,
            offset_from_center=0.0,
        )
        info = {**event, "target": target, "shift": shift, "offset": self._race_lane_offset}
        debug_log.info("race", "évitement", vehicleId=vehicle_id, **info)
        self._emit({"type": "avoidance", "vehicleId": vehicle_id, **info})

    def stop_mapped_race(self) -> dict[str, Any]:
        vid = self.track.race_vehicle
        out = self.track.stop_race()
        self._race_last_cmd_speed = None
        if vid:
            try:
                self._set_race_lights(vid, "off")
            except Exception:
                pass
            self._race_light_mode = None
            try:
                self.panic_stop(vid)
            except Exception:
                pass
        else:
            self._race_light_mode = None
        return out

    def assert_control(self, vehicle_id: str) -> dict[str, Any]:
        cfg = self._desired.get(vehicle_id) or {}
        applied: dict[str, Any] = {}
        if cfg.get("connect"):
            self._publish_vehicle(vehicle_id, "connect", {"value": True})
            applied["connect"] = True
        if "velocity" in cfg:
            # Remember + publish without toggling hold (caller may be reconnect).
            self._remember(
                vehicle_id,
                velocity=cfg["velocity"],
                acceleration=cfg.get("acceleration", 1000),
            )
            self._publish_speed(
                vehicle_id,
                int(cfg["velocity"]),
                int(cfg.get("acceleration", 1000)),
            )
            applied["speed"] = True
        if "lane" in cfg:
            lane = cfg["lane"]
            self.set_lane(
                vehicle_id,
                offset=lane.get("offset", 0),
                velocity=lane.get("velocity", 300),
                acceleration=lane.get("acceleration", 800),
                offset_from_center=lane.get("offsetFromCenter"),
            )
            applied["lane"] = True
        if "lights" in cfg:
            self.set_lights(vehicle_id, cfg["lights"])
            applied["lights"] = True
        self._emit({"type": "assertControl", "vehicleId": vehicle_id, "applied": applied})
        return applied

    def set_hold_hz(self, hz: float) -> dict[str, Any]:
        self._hold_hz = max(_HOLD_MIN_HZ, min(_HOLD_MAX_HZ, float(hz)))
        # La boucle Hold relit _hold_hz à chaque tick — pas besoin de relancer le thread.
        self._emit({"type": "holdHzSet", "holdHz": self._hold_hz})
        return {"ok": True, "holdHz": self._hold_hz}

    def set_hold(self, vehicle_id: str, enabled: bool) -> None:
        self._hold_enabled[vehicle_id] = bool(enabled)
        stats = self._hold_stats.setdefault(
            vehicle_id, {"sent": 0, "lastSentAt": None, "active": False}
        )
        stats["active"] = bool(enabled)
        if enabled and (self._hold_thread is None or not self._hold_thread.is_alive()):
            self._hold_stop.clear()
            self._hold_thread = threading.Thread(target=self._hold_loop, daemon=True)
            self._hold_thread.start()
        if not any(self._hold_enabled.values()):
            self._hold_stop.set()
        self._emit(
            {
                "type": "holdChanged",
                "vehicleId": vehicle_id,
                "enabled": bool(enabled),
                "holdHz": self._hold_hz,
                "holdStats": dict(self._hold_stats.get(vehicle_id) or {}),
            }
        )

    # ----- internals -----

    def _connect_sync(self) -> None:
        client_id = f"hyperdrive-remote-{self.caller_id}"
        debug_log.info(
            "mqtt",
            "connect_sync start",
            broker=f"{self.host}:{self.port}",
            username=self.username or None,
            clientId=client_id,
        )

        # Match MQTT Explorer: mqtt:// host:1883, optional user/pass, no TLS.
        # Own reconnect scheduler only — paho auto-reconnect + force drop fought each other.
        client = mqtt.Client(
            mqtt.CallbackAPIVersion.VERSION2,
            client_id=client_id,
            protocol=mqtt.MQTTv311,
            clean_session=True,
            reconnect_on_failure=False,
        )
        # Last Will : si app.py disparaît sans se déconnecter proprement (crash, Wi‑Fi perdu),
        # le broker publie lui-même l'événement panic → toutes nos voitures s'arrêtent.
        client.will_set(f"{KILLSWITCH_TOPIC}/lwt", json.dumps(KILLSWITCH_MESSAGE), qos=1, retain=False)
        # MQTT Explorer profile has username but NO password field → do not send empty password.
        if self.username:
            pw = self.password if self.password else None
            client.username_pw_set(self.username, pw)
            debug_log.info("mqtt", "auth set", username=self.username, passwordSet=bool(pw))

        connected = threading.Event()
        failed_reason: list[str] = []
        first_connect = {"done": False}

        def on_connect(c, userdata, flags, reason_code, properties=None):
            ok = mqtt_rc_ok(reason_code)
            debug_log.info(
                "mqtt",
                "on_connect",
                ok=ok,
                reason=str(reason_code),
                flags=str(flags),
                sessionPresent=getattr(flags, "session_present", None),
            )
            if not ok:
                failed_reason.append(str(reason_code))
                self._connecting = False
                connected.set()
                return
            self._connected = True
            self._connecting = False
            self._reconnect_failures = 0
            connected.set()
            try:
                self._apply_subscriptions(c)
            except Exception as exc:
                debug_log.exception("mqtt", "subscribe after connect failed", exc)
            # Always start host discovery as soon as MQTT is up (server boot + reconnect).
            def _boot_discover() -> None:
                try:
                    time.sleep(0.15)
                    self.discover(True)
                    debug_log.info("mqtt", "boot discover sent on Anki/Hosts/U/I/{callerId}")
                except Exception as exc:
                    debug_log.exception("mqtt", "boot discover failed", exc)
                self._reassert_all()

            threading.Thread(target=_boot_discover, name="mqtt-boot-discover", daemon=True).start()
            if first_connect["done"]:
                debug_log.info("mqtt", "auto-reconnected — discover + hold restored")
            first_connect["done"] = True
            self._emit({"type": "mqttConnected", "broker": f"{self.host}:{self.port}"})

        def on_disconnect(c, userdata, flags, reason_code, properties=None):
            debug_log.warn("mqtt", "on_disconnect", reason=str(reason_code))
            self._connected = False
            self._connecting = False
            self._reconnect_failures += 1
            self._emit({"type": "mqttDisconnected", "reason": str(reason_code)})
            # Recreate clean client (same approach as re-running test_mqtt.py)
            if self._want_connected:
                self._schedule_reconnect()

        def on_message(c, userdata, msg):
            try:
                payload = json.loads(msg.payload.decode("utf-8"))
            except Exception:
                payload = {"raw": msg.payload.decode("utf-8", errors="replace")}
            # MQTT Explorer history looks like a list; live msgs are objects.
            if isinstance(payload, list):
                payload = payload[-1] if payload else {}
            if not isinstance(payload, dict):
                payload = {"value": payload}
            # Do not flood UI/debug with every battery tick — route only.
            self._route(msg.topic, payload)

        client.on_connect = on_connect
        client.on_disconnect = on_disconnect
        client.on_message = on_message

        with self._lock:
            self._client = client

        def fail(message: str, *, level: str = "ERROR", exc: BaseException | None = None) -> None:
            if exc is not None:
                debug_log.exception("mqtt", "connect_sync failed", exc)
            else:
                debug_log.write(level, "mqtt", message)
            self._connecting = False
            self._reconnect_failures += 1
            self._emit({"type": "mqttError", "message": message})
            if self._client is client:
                with self._lock:
                    to_drop = self._detach_client_unlocked()
                self._close_client(to_drop)
            if self._want_connected:
                self._schedule_reconnect()

        try:
            # Même ordre que tools/test_mqtt.py (validé sur le Wi‑Fi du lab)
            client.connect(self.host, self.port, keepalive=60)
            client.loop_start()
            got_connack = connected.wait(timeout=12)
        except Exception as exc:
            fail(f"connect failed: {exc}", exc=exc)
            return
        if not got_connack:
            fail("CONNACK timeout (12s)")
        elif failed_reason:
            fail(f"MQTT rejected: {failed_reason[0]}")

    def _detach_client_unlocked(self) -> Any:
        """Clear client refs under lock; caller must _close_client outside the lock."""
        client = self._client
        self._client = None
        self._connected = False
        self._connecting = False
        return client

    def _close_client(self, client: Any) -> None:
        if client is None:
            return
        try:
            client.loop_stop()
        except Exception:
            pass
        try:
            client.disconnect()
        except Exception:
            pass

    def _publish(self, topic: str, payload: dict[str, Any]) -> None:
        raw = json.dumps(payload)
        client = self._client
        if not client or not self._connected:
            raise RuntimeError("MQTT not connected")
        client.publish(topic, raw, qos=1)
        self._emit({"type": "mqttOut", "topic": topic, "payload": payload})

    def _subscribe_vehicle(self, vehicle_id: str) -> None:
        if vehicle_id in self._subscribed_vehicles:
            return
        client = self._client
        if not client or not self._connected:
            return
        # Avoid Anki/Vehicles/U/+/S/# global flood (battery Hz) — selective topics only.
        # Chemin lab: Anki/Vehicles/U/{id}/E/wheelDistance
        patterns = [
            f"Anki/Vehicles/U/{vehicle_id}/S/online",
            f"Anki/Vehicles/U/{vehicle_id}/S/status",
            f"Anki/Vehicles/U/{vehicle_id}/S/onTrack",
            f"Anki/Vehicles/U/{vehicle_id}/S/battery/level",
            f"Anki/Vehicles/U/{vehicle_id}/E/wheelDistance",
            f"Anki/Vehicles/U/{vehicle_id}/E/track",
            f"Anki/Vehicles/U/{vehicle_id}/E/#",
            # Confirmation par le host des abonnements dynamiques (killswitch)
            f"Anki/Vehicles/U/{vehicle_id}/S/DIT/speedSubscription",
        ]
        for t in patterns:
            client.subscribe(t, qos=1)
        self._subscribed_vehicles.add(vehicle_id)
        self._emit({"type": "subscription", "vehicleId": vehicle_id, "topics": patterns})

    def _remember(self, vehicle_id: str, **fields: Any) -> None:
        cfg = self._desired.setdefault(vehicle_id, {})
        for k, v in fields.items():
            if v is not None:
                cfg[k] = v

    def _hold_refresh(self, vehicle_id: str, *, tick: int) -> None:
        """Réaffirme vitesse (toujours) et feux (moins souvent). Jamais lane (manœuvres)."""
        cfg = self._desired.get(vehicle_id) or {}
        if "velocity" not in cfg:
            return
        velocity = int(cfg["velocity"])
        if velocity <= 0:
            return
        acceleration = int(cfg.get("acceleration", 1200))
        self._publish_speed(vehicle_id, velocity, acceleration)
        # Feux : réaffirmation périodique sans spam (tous les N ticks)
        if cfg.get("lights") and tick % _HOLD_LIGHTS_EVERY_N == 0:
            try:
                self.set_lights(vehicle_id, cfg["lights"])
            except Exception as exc:
                debug_log.warn("mqtt", "hold lights refresh failed", vehicleId=vehicle_id, error=str(exc))
        stats = self._hold_stats.setdefault(
            vehicle_id, {"sent": 0, "lastSentAt": None, "active": True}
        )
        stats["sent"] = int(stats.get("sent") or 0) + 1
        stats["lastSentAt"] = time.time()
        stats["active"] = True

    def _hold_loop(self) -> None:
        while True:
            period = 1.0 / max(_HOLD_MIN_HZ, min(_HOLD_MAX_HZ, float(self._hold_hz)))
            if self._hold_stop.wait(period):
                return
            if not self._connected:
                continue
            self._hold_tick = (self._hold_tick + 1) % 10_000
            for vid, on in list(self._hold_enabled.items()):
                if not on:
                    continue
                try:
                    self._hold_refresh(vid, tick=self._hold_tick)
                except Exception as exc:
                    debug_log.warn("mqtt", "hold refresh failed", vehicleId=vid, error=str(exc))
            # Snapshot léger pour l’UI (stats Hold)
            if any(self._hold_enabled.values()):
                self._emit(
                    {
                        "type": "holdTick",
                        "holdHz": self._hold_hz,
                        "holdStats": {k: dict(v) for k, v in self._hold_stats.items()},
                        "hold": dict(self._hold_enabled),
                    }
                )

    def _emit(self, event: dict[str, Any]) -> None:
        event.setdefault("ts", time.time())
        for listener in list(self._listeners):
            try:
                listener(event)
            except Exception:
                pass

    def _base_subscribe_topics(self) -> list[str]:
        # Narrow filters: full Vehicles/+/S/# caused MQTT drops (Unspecified error)
        # while short test_mqtt (3s) still succeeded.
        return [
            "Anki/Hosts/U/+/E/#",
            "Anki/Hosts/U/+/S/online",
            "Anki/Hosts/U/+/S/discover",
            "Anki/Hosts/U/+/E/vehicle/discovered/+",
            "Anki/Vehicles/U/+/S/online",
            "Anki/Vehicles/U/+/S/status",
            # Toujours écouter les traits roues (mapping / latence / course)
            "Anki/Vehicles/U/+/E/wheelDistance",
            # ID de type de pièce Anki (renfort mapping, avec wheelDistance)
            "Anki/Vehicles/U/+/E/track",
            # Intents d’autres clients (détection conflits) — callerId = dernier segment
            "Anki/Vehicles/U/+/I/+",
            # Killswitch : app.py écoute aussi l'événement panic (quel que soit l'émetteur)
            KILLSWITCH_FILTER,
        ]

    def _apply_subscriptions(self, client: mqtt.Client) -> None:
        # Nouvelle session : ré-armer le killswitch des voitures au prochain intent.
        self._killswitch_armed.clear()
        self._base_topics = self._base_subscribe_topics()
        for t in self._base_topics:
            client.subscribe(t, qos=1)
        # Re-subscribe per-vehicle patterns after reconnect
        self._subscribed_vehicles.clear()
        for vid in list(self._vehicles.keys()):
            self._subscribe_vehicle(vid)
        debug_log.info("mqtt", "subscribed", topics=self._base_topics)

    def _reassert_all(self) -> None:
        for vid, on in list(self._hold_enabled.items()):
            if on:
                try:
                    self.assert_control(vid)
                except Exception as exc:
                    debug_log.warn("mqtt", "reassert failed", vehicleId=vid, error=str(exc))

    def _upsert_vehicle(
        self,
        vid: str,
        *,
        model: str | None = None,
        rssi: int | None = None,
        status: str | None = None,
        announce: bool = False,
    ) -> dict[str, Any]:
        if vid.upper().startswith("SIM"):
            return {}
        with self._lock:
            is_new = vid not in self._vehicles
            prev = self._vehicles.get(vid) or {
                "id": vid,
                "connected": False,
                "status": "discovered",
                "model": None,
                "rssi": None,
                "onTrack": None,
                "batteryLevel": None,
                "charging": None,
                "speed": None,
            }
            prev["id"] = vid
            prev["lastSeen"] = time.time()
            if model:
                prev["model"] = model
            if rssi is not None:
                prev["rssi"] = rssi
            if status:
                prev["status"] = status
            self._vehicles[vid] = prev
            snap = dict(prev)
        # Annonce une seule fois (le spam batterie inondait le WS et l'UI).
        if (is_new or announce) and vid not in self._announced:
            self._announced.add(vid)
            self._subscribe_vehicle(vid)
            self._emit({
                "type": "vehicleDiscovered",
                "vehicleId": vid,
                "model": snap.get("model"),
                "rssi": snap.get("rssi"),
            })
        return snap

    def _handle_foreign_intent(
        self, vehicle_id: str, foreign_caller: str, payload: dict[str, Any]
    ) -> None:
        """Compare intents d'autres callerId avec nos consignes (broker partagé)."""
        if not foreign_caller or foreign_caller == self.caller_id:
            return
        intent_type = str(payload.get("type") or "").strip()
        if not intent_type:
            return
        # Ignorer nos propres echoes éventuels / types non conflictuels
        if intent_type in {"cancelLane"}:
            return
        pl = payload.get("payload") if isinstance(payload.get("payload"), dict) else {}
        desired = self._desired.get(vehicle_id) or {}
        local_val: Any = None
        foreign_val: Any = None
        conflict = False

        if intent_type == "speed":
            foreign_val = pl.get("velocity")
            local_val = desired.get("velocity")
            if local_val is not None and foreign_val is not None:
                try:
                    conflict = abs(int(foreign_val) - int(local_val)) > 15
                except (TypeError, ValueError):
                    conflict = True
        elif intent_type == "lights":
            local_val = "preset/custom" if desired.get("lights") or desired.get("lightPreset") else None
            foreign_val = "lights"
            conflict = local_val is not None
        elif intent_type == "lane":
            foreign_val = pl.get("offset")
            lane = desired.get("lane") if isinstance(desired.get("lane"), dict) else {}
            local_val = lane.get("offset")
            if local_val is not None and foreign_val is not None:
                try:
                    conflict = abs(float(foreign_val) - float(local_val)) > 2.0
                except (TypeError, ValueError):
                    conflict = True
        elif intent_type == "connect":
            foreign_val = pl.get("value")
            local_val = desired.get("connect")
            conflict = local_val is True and foreign_val is False
        else:
            return

        if not conflict:
            return

        info = {
            "vehicleId": vehicle_id,
            "command": intent_type,
            "localValue": local_val,
            "foreignValue": foreign_val,
            "foreignCallerId": foreign_caller,
            "holdActive": bool(self._hold_enabled.get(vehicle_id)),
            "ts": time.time(),
        }
        self._conflicts[vehicle_id] = info
        self._emit({"type": "intentConflict", **info})

    def _route(self, topic: str, payload: dict[str, Any]) -> None:
        parts = topic.split("/")

        if topic == KILLSWITCH_TOPIC or topic.startswith(KILLSWITCH_TOPIC + "/"):
            source = topic[len(KILLSWITCH_TOPIC) + 1:] or "mqtt"
            self._on_killswitch(source)
            return

        # Confirmation host : Anki/Vehicles/U/{id}/S/DIT/speedSubscription = liste des filtres
        if len(parts) == 7 and parts[4:] == ["S", "DIT", "speedSubscription"]:
            vid = parts[3]
            value = payload.get("value") if isinstance(payload, dict) else None
            filters = value if isinstance(value, list) else [value]
            armed = KILLSWITCH_FILTER in filters
            if armed:
                self._killswitch_confirmed.add(vid)
            else:
                self._killswitch_confirmed.discard(vid)
            self._emit({"type": "killswitchArmed", "vehicleId": vid, "armed": armed, "filters": filters})
            return

        if "discovered" in parts:
            try:
                idx = parts.index("discovered")
                vid = parts[idx + 1]
            except (ValueError, IndexError):
                return
            value = payload.get("value") if isinstance(payload, dict) else None
            model = None
            rssi = None
            if isinstance(value, dict):
                model = value.get("model")
                rssi = value.get("rssi")
            self._upsert_vehicle(vid, model=model, rssi=rssi, announce=True)
            return

        # Chemin: Anki/Vehicles/U/{vehicleId}/… (MQTT Explorer: Anki → Vehicles → U → id → E → wheelDistance)
        vehicles_branch = parts[1].lower() if len(parts) > 1 else ""
        if (
            len(parts) >= 4
            and parts[0] == "Anki"
            and vehicles_branch in {"vehicles", "vehicules"}
            and parts[2] == "U"
        ):
            vid = parts[3]
            if not vid or vid in {"I", "D"}:
                return
            # Intent externe : Anki/Vehicles/U/{vid}/I/{callerId}
            if len(parts) >= 6 and parts[4] == "I":
                foreign_caller = parts[5]
                self._handle_foreign_intent(vid, foreign_caller, payload if isinstance(payload, dict) else {})
                return
            self._upsert_vehicle(vid)
            # Inventaire des événements publiés par le host (ex. ID de pièce de piste) :
            # chaque nouveau topic est noté une fois dans debug.log avec un exemple.
            suffix = "/".join(parts[4:])
            if suffix not in self._seen_vehicle_topics:
                self._seen_vehicle_topics.add(suffix)
                debug_log.info("mqtt", "nouveau topic véhicule", topic=f"Anki/Vehicles/U/<id>/{suffix}", sample=payload)
            leaf = parts[-1]
            parent = parts[-2] if len(parts) >= 2 else ""
            # Exact: …/E/wheelDistance
            is_wheel_distance = leaf == "wheelDistance" and parent == "E"
            val = payload.get("value") if isinstance(payload, dict) else None
            changed = False
            snap: dict[str, Any] | None = None
            wd: tuple[str, float, float, Any] | None = None
            with self._lock:
                v = self._vehicles.setdefault(vid, {"id": vid, "connected": False, "status": "unknown"})
                v["lastSeen"] = time.time()
                if leaf == "connection" or parent == "connection":
                    if isinstance(val, bool):
                        v["connected"] = val
                        v["status"] = "connected" if val else "disconnected"
                        changed = True
                elif leaf == "status":
                    if isinstance(val, str):
                        v["status"] = val
                        v["connected"] = val == "connected"
                        changed = True
                elif leaf == "level" and "battery" in parts:
                    if isinstance(val, (int, float)):
                        v["batteryLevel"] = int(val)
                        changed = True
                elif leaf == "charging":
                    if isinstance(val, bool):
                        v["charging"] = val
                        changed = True
                elif leaf == "onTrack":
                    if isinstance(val, bool):
                        v["onTrack"] = val
                        changed = True
                elif leaf == "speed" and parent == "E":
                    if isinstance(val, (int, float)):
                        v["speed"] = int(val)
                        changed = True
                elif leaf == "rssi":
                    if isinstance(val, (int, float)):
                        v["rssi"] = int(val)
                        changed = True
                elif leaf == "track" and parent == "E":
                    # Ex. {"trackID": 33, "trackLocation": 5, "direction": "left"}
                    track_val = val if isinstance(val, dict) else None
                    if track_val is None and isinstance(payload, dict) and isinstance(payload.get("payload"), dict):
                        track_val = payload.get("payload")
                    if isinstance(track_val, dict) and track_val.get("trackID") is not None:
                        try:
                            tid = int(track_val["trackID"])
                        except (TypeError, ValueError):
                            tid = None
                        if tid is not None:
                            v["lastTrack"] = {
                                "trackId": tid,
                                "trackLocation": track_val.get("trackLocation"),
                                "direction": track_val.get("direction"),
                                "ts": payload.get("timestamp") if isinstance(payload, dict) else time.time(),
                            }
                            changed = True
                            if self.track.mapping:
                                debug_log.info(
                                    "mqtt",
                                    "track",
                                    topic=f"Anki/Vehicles/U/{vid}/E/track",
                                    vehicleId=vid,
                                    trackId=tid,
                                    trackLocation=track_val.get("trackLocation"),
                                )
                elif is_wheel_distance:
                    left = right = None
                    candidates = [val]
                    if isinstance(payload, dict):
                        candidates.extend([payload.get("payload"), payload])
                    for cand in candidates:
                        if isinstance(cand, dict) and cand.get("left") is not None and cand.get("right") is not None:
                            left = cand.get("left")
                            right = cand.get("right")
                            break
                    if left is not None and right is not None:
                        v["wheelDistance"] = {"left": left, "right": right}
                        # Associer le dernier E/track vu juste avant ce trait (pièce quittée).
                        track_snap = v.pop("lastTrack", None)
                        changed = True
                        wd = (
                            vid,
                            float(left),
                            float(right),
                            payload.get("timestamp") if isinstance(payload, dict) else None,
                            track_snap,
                        )
                        if self.track.mapping or self.track.latency_active or self.track.race_active:
                            debug_log.info(
                                "mqtt",
                                "wheelDistance",
                                topic=f"Anki/Vehicles/U/{vid}/E/wheelDistance",
                                vehicleId=vid,
                                left=left,
                                right=right,
                                trackId=(track_snap or {}).get("trackId") if track_snap else None,
                                mapping=self.track.mapping,
                            )
                snap = dict(v)
            # wheelDistance handled outside lock (may set_speed for race / latency stop)
            if wd is not None:
                vid_u = vid.upper()
                pending_latency = (
                    self.track.latency_active
                    and (self.track.latency_vehicle or "").upper() == vid_u
                )
                was_mapping = (
                    self.track.mapping
                    and (self.track.mapping_vehicle or "").upper() == vid_u
                )
                in_race = (
                    self.track.race_active
                    and (self.track.race_vehicle or "").upper() == vid_u
                )
                self.track.on_wheel_distance(wd[0], wd[1], wd[2], wd[3], track=wd[4] if len(wd) > 4 else None)
                if pending_latency and self.track.latency_result:
                    try:
                        self.panic_stop(vid)
                    except Exception:
                        pass
                elif was_mapping and not self.track.mapping:
                    # Fin des 2 tours (n×2 mesures) → stop + strobe 5 s
                    self._on_mapping_complete(vid)
                elif in_race and self.track.race_active:
                    try:
                        segs = (self.track.map or {}).get("segments") or []
                        if segs:
                            self._apply_race_plan(vid, self.track.race_speed_plan())
                            self._apply_avoidance(vid)
                    except Exception as exc:
                        debug_log.warn("mqtt", "race speed apply failed", error=str(exc))
            if changed and snap is not None and leaf in {
                "status", "connection", "speed", "onTrack", "level", "rssi", "wheelDistance", "track",
            }:
                self._emit({"type": "vehicleUpdate", "vehicleId": vid, "state": snap})
