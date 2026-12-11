"""
Killswitch indépendant d'app.py — à lancer depuis n'importe quel PC du Wi‑Fi `hyperdrive` :

  python tools/killswitch.py            # un seul arrêt d'urgence
  python tools/killswitch.py --loop     # Entrée = arrêt d'urgence, Ctrl+C pour quitter

Il publie UN événement sur RemoteControl/<ns>/E/vehicles/panic/killswitch. Le host Hyperdrive
y a abonné chaque voiture commandée par app.py (intent `speedSubscription`), donc il applique
vitesse 0 à toutes ces voitures, même si app.py est planté. app.py, s'il tourne, reçoit aussi
l'événement et coupe course / mapping / Hold.

Ce programme ne connaît ni les voitures ni app.py : seulement le broker et le topic (EDA).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading

import paho.mqtt.client as mqtt

HOST = "10.42.0.1"
PORT = 1883
USER = "Your_mom"
NS = os.environ.get("HYPERDRIVE_KILLSWITCH_NS", "hyperdrive-remote")
MESSAGE = {"type": "speed", "payload": {"velocity": 0, "acceleration": 2000}}


def main() -> int:
    parser = argparse.ArgumentParser(description="Arrêt d'urgence événementiel (MQTT)")
    parser.add_argument("--host", default=HOST)
    parser.add_argument("--port", type=int, default=PORT)
    parser.add_argument("--user", default=USER)
    parser.add_argument("--ns", default=NS, help="espace de noms RemoteControl/<ns>/…")
    parser.add_argument("--loop", action="store_true", help="Entrée = arrêt, Ctrl+C pour quitter")
    args = parser.parse_args()
    topic = f"RemoteControl/{args.ns}/E/vehicles/panic/killswitch"

    connected = threading.Event()
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"killswitch-{os.getpid()}")
    if args.user:
        client.username_pw_set(args.user, None)
    client.on_connect = lambda c, u, f, rc, p=None: connected.set()
    try:
        client.connect(args.host, args.port, keepalive=30)
    except OSError as exc:
        print(f"Broker injoignable ({args.host}:{args.port}) : {exc}")
        return 2
    client.loop_start()
    if not connected.wait(timeout=8):
        print("Pas de CONNACK du broker")
        return 2

    def fire() -> None:
        info = client.publish(topic, json.dumps(MESSAGE), qos=1)
        info.wait_for_publish(timeout=3)
        print(f"KILLSWITCH → {topic}")

    try:
        fire()
        while args.loop:
            input("Entrée = arrêt d'urgence · Ctrl+C = quitter ")
            fire()
    except (KeyboardInterrupt, EOFError):
        print()
    finally:
        client.loop_stop()
        client.disconnect()
    return 0


if __name__ == "__main__":
    sys.exit(main())
