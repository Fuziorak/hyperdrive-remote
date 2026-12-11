# Hyperdrive Remote

Interface web event-driven pour piloter les véhicules Anki Overdrive via MQTT (réseau `hyperdrive` — UNIFR).

**Repo :** [github.com/Fuziorak/hyperdrive-remote](https://github.com/Fuziorak/hyperdrive-remote) · **Doc technique :** [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)

## Prérequis

1. Rejoindre le Wi‑Fi **SSID `hyperdrive`**.
2. Broker MQTT : `10.42.0.1:1883` (utilisateur `Your_mom`, sans mot de passe en général).
3. Python 3.10+.

## Installation

```bash
git clone https://github.com/Fuziorak/hyperdrive-remote.git
cd hyperdrive-remote
pip install -r requirements.txt
```

## Lancer

**Windows :** double-clic sur `launchers/start_hyperdrive.vbs` (ou sur un raccourci bureau vers ce fichier). Le lanceur arrête une ancienne instance, démarre le serveur sans console et ouvre le navigateur.

**macOS :** double-clic sur `launchers/Launch Hyperdrive Apple.command`. Au premier lancement, il crée un environnement `.venv` à la racine du projet et installe les dépendances (Internet requis). Ensuite, il démarre le serveur et ouvre le navigateur.

- Si macOS refuse : clic droit sur le fichier → **Ouvrir** → **Ouvrir** (une seule fois).
- Si « permission refusée » (ZIP téléchargé depuis GitHub) : `chmod +x "launchers/Launch Hyperdrive Apple.command"`.
- Garde la fenêtre Terminal ouverte : la fermer arrête le serveur.

**Manuel (depuis la racine du projet) :**

```bash
python backend/app.py
```

Puis ouvre [http://127.0.0.1:5050](http://127.0.0.1:5050).

**Tester seulement la connexion MQTT** (sur le Wi‑Fi hyperdrive) :

```bash
python tools/test_mqtt.py
```

## Utilisation

L'interface a trois vues.

**Pilotage**
- La connexion MQTT et le scan des véhicules sont automatiques au démarrage.
- Clique un véhicule du garage (vue Config) pour l'assigner à la piste A, puis B. Les boutons A/B forcent la piste.
- Chaque cockpit : vitesse, voie, feux (presets ou réglage par canal), **Hold** (republication 1–10 Hz), **Sync** (réaffirme les consignes), **STOP**.
- **Clavier WASD** : W/S vitesse, A/D voie (touches maintenues), Espace = valeurs par défaut, 1/2 = piste A/B.
- Une bannière s'affiche si un autre appareil du broker commande la même voiture.

**Course**
- **Mapper** (piste officielle Anki Overdrive) : la voiture de la piste A fait 2 tours à 500 max. Laisse **Nombre de bouts = 0 (auto)** : le tour se ferme au 2ᵉ passage sur la ligne de départ. Sinon, indique le nombre de traits par tour (la pièce départ/arrivée compte pour 2). Ensuite, **Sauver** la map sous un nom.
- Les pièces sont reconnues par leurs longueurs (droit ≈ 55 cm, virages = quarts de cercle officiels). Si le host a perdu un trait, le virage manquant est **déduit** pour refermer la boucle (pointillés fins) et le mapping fait un 2ᵉ tour pour confirmer.
- Le statut du circuit fait le bilan des virages (ex. `7 D / 3 G ✓ · 1 déduit`). Une boucle fermée fait 360°. Si un ⚠ s'affiche, la voiture a mal lu une pièce : clique-la sur le circuit et corrige-la (Droit / ↰ Gauche / ↱ Droite ; Auto annule la correction). Les pièces corrigées apparaissent en pointillés.
- **Course map** : choisis une map sauvegardée, règle les vitesses (droits / bout avant virage / virages / nombre de bouts freinés), puis **Lancer**. Clique un segment du circuit pour choisir le départ.
- **Obstacles** : clique un bout du circuit, puis Obstacle ◀ Gauche / Droite ▶ (Aucun pour retirer). L'obstacle est au milieu du bout, dans le sens de circulation, et apparaît en triangle rouge. En course, la voiture passe sur la voie extrême opposée un bout avant l'obstacle, puis revient au centre au bout suivant l'obstacle.
- **STOP ALL** = killswitch MQTT : un seul événement `RemoteControl/hyperdrive-remote/E/vehicles/panic/…` arrête toutes les voitures commandées (le host y a abonné chaque voiture). Il marche aussi depuis un autre PC avec `python tools/killswitch.py` (`--loop` : Entrée = arrêt), et automatiquement si app.py plante (Last Will MQTT).
- En course, la position se recale automatiquement à chaque passage sur la ligne de départ (trait perdu ou départ mal choisi).
- Toute commande manuelle (vitesse, voie, STOP) reprend immédiatement la main sur la course ou le mapping.
- Le chronomètre (Départ / Tour / Fin / Reset) est manuel.

**Config**
- Garage, ajout manuel d'un ID, profils (intégrés + les tiens, stockés dans le navigateur), réglages du broker, fréquence du Hold, debug.

## Structure

```
backend/    serveur Python — app.py (Flask), mqtt_bridge.py, track_map.py, lights.py,
            race_journal.py, debug_log.py
frontend/   index.html, styles.css, modules JS (main.js = point d'entrée)
maps/       map active (track.json) + last_course.txt
courses/    maps sauvegardées (<nom>.json)
launchers/  lanceurs Windows (.vbs/.bat/.ps1) et macOS (.command)
tools/      test_mqtt.py, killswitch.py (arrêt d'urgence indépendant d'app.py)
docs/       ARCHITECTURE.md
logs/       debug.log (généré, non versionné)
```

```
Navigateur ⇄ HTTP + WebSocket ⇄ backend/app.py ⇄ MqttBridge (+ TrackController) ⇄ MQTT ⇄ Host Hyperdrive → voitures
                                                                                   ▲
                   tools/killswitch.py / STOP ALL / Last Will ── événement panic ──┘
```

Détails (topics, payloads, API, algorithmes de mapping et de course) : [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Journal de debug (`logs/debug.log`)

Une ligne JSON par événement. Chaque course est journalisée avec `"source": "race"` et un `raceId` (ex. `R20261124-134918`) :

- `RACE START` : heure, état de la voiture, configuration du code (révision git, vitesses, profil par bout, carte, Hold).
- `trait` : une ligne par trait mesuré (L/R mesuré vs attendu, ratio, `matched`, drapeau si trait perdu ou parasite suspecté).
- `CMD vitesse` / `CMD feux` : chaque consigne envoyée (les renvois Hold identiques sont comptés, pas listés).
- `CAR état` : changements d'état de la voiture.
- `CONFLIT D'INTENTION` : un autre appareil a commandé la même voiture.
- `RACE STOP` : raison, durée, pourcentage de traits cohérents avec la carte, résumé des commandes.

Filtrer : `rg '"source": "race"' logs/debug.log`.

## Docs du lab

- API : `http://10.42.0.1:9001`
- Web : `http://10.42.0.1:18443`
