# Hyperdrive Remote — architecture technique

Ce document décrit comment fonctionne le programme et quelles informations circulent (MQTT, HTTP, WebSocket, UI). Il sert aussi de contexte projet à coller dans un assistant IA.

## 1. But

Interface web « remote » pour piloter des voitures Anki Overdrive sur le réseau du lab UNIFR (Wi‑Fi `hyperdrive`). Le remote :

- se connecte au broker MQTT du lab ;
- découvre les voitures et en assigne jusqu'à 2 (pistes A et B) ;
- envoie des commandes (connexion, vitesse, voie, feux) ;
- affiche la télémétrie ;
- cartographie la piste à partir des événements `wheelDistance` ;
- lance une course automatique sur une map sauvegardée.

Ce n'est pas le firmware Anki : c'est un pont Flask + MQTT + UI navigateur.

## 2. Vue d'ensemble

```
Navigateur  (frontend/ : index.html + modules ES)
    │  REST /api/*   +   WebSocket /ws (événements)
    ▼
backend/app.py          Flask : routes, diffusion WebSocket, démarrage
    │
backend/mqtt_bridge.py  MqttBridge : client MQTT, intents, Hold, conflits, feux de course
backend/track_map.py    TrackController : mapping 2 tours, géométrie, profil de course
backend/lights.py       canaux / effets / presets de feux
backend/race_journal.py journal de course → logs/debug.log
backend/debug_log.py    journal JSON lignes → logs/debug.log
    │  MQTT publish / subscribe          (+ Last Will = événement panic si app.py meurt)
    ▼
Broker du lab 10.42.0.1:1883 (user « Your_mom », mot de passe vide) — host id « hyperdrive »
    ▲                         ▼
    │                   Host Anki Hyperdrive → voitures en Bluetooth
    │
tools/killswitch.py  (client MQTT indépendant : publie l'événement panic)
```

### Killswitch sur le schéma MQTT

Le killswitch suit le modèle du cours (README Hyperdrive, « dynamic intent providers ») : la commande d'arrêt n'est pas un appel direct à une voiture, c'est un **événement** sur un topic dont l'émetteur ne connaît ni les voitures ni app.py.

```
                 (1) armement, 1× par voiture et par session MQTT
 app.py ──intent speedSubscription──▶ Anki/Vehicles/U/{id}/I/{callerId}
          payload {topic: "RemoteControl/hyperdrive-remote/E/vehicles/panic/#", subscribe: true}
                                         │
                 host ◀──────────────────┘   confirme sur Anki/Vehicles/U/{id}/S/DIT/speedSubscription
                                             (événement UI « killswitchArmed »)

                 (2) déclenchement : n'importe quel émetteur
 bouton STOP ALL (UI → POST /api/killswitch → app.py) ─┐
 tools/killswitch.py (autre PC, app.py planté) ────────┼─▶ RemoteControl/hyperdrive-remote/E/vehicles/panic/<source>
 Last Will du broker (app.py perd la connexion) ───────┘      {"type":"speed","payload":{"velocity":0,"acceleration":2000}}
                                                                    │
                       ┌────────────────────────────────────────────┤
                       ▼                                            ▼
     host : speed 0 sur chaque voiture abonnée     app.py (abonné au même filtre) : coupe course,
                                                   mapping, Hold + speed 0 direct (secours)
```

Pourquoi c'est pertinent pour le cours (EDA) :

- **Découplage** : l'émetteur ne fait que publier un événement ; le host et app.py y réagissent chacun de leur côté. Aucun appel direct, aucune liste de voitures dans le killswitch.
- **Abonnement dynamique** (exigence « no hard-coding of subscriptions ») : c'est app.py, en orchestrateur, qui branche chaque voiture sur le topic panic via `speedSubscription`.
- **Fail-safe** : grâce au *Last Will and Testament* MQTT, le broker publie lui-même l'événement si app.py disparaît (crash, Wi‑Fi coupé). Sans ça, une voiture garderait sa dernière vitesse.
- **Plusieurs consommateurs** du même événement : le host (arrêt) et app.py (UI, course, Hold), sans couplage entre eux.

Espace de noms : `hyperdrive-remote` (variable d'environnement `HYPERDRIVE_KILLSWITCH_NS`). Il est stable, contrairement au callerId aléatoire, pour qu'un killswitch externe puisse le viser. Seules les voitures **commandées** par app.py sont armées, jamais celles des autres groupes.

À vérifier au lab avec MQTT Explorer : l'apparition de notre filtre dans `S/DIT/speedSubscription` et l'arrêt effectif par le host. Le README du cours ne précise pas si le message sur le topic doit être l'intent complet (`{type, payload}`) ou le seul `payload`. Le code envoie l'intent complet. app.py renvoie de toute façon vitesse 0 en direct tant qu'il tourne.

`MqttBridge` est le seul orchestrateur. L'ancien `orchestrator.py` (une première version jamais branchée) a été supprimé ; seules ses constantes de feux ont été gardées, dans `lights.py`.

### Arborescence

| Dossier | Contenu |
|---|---|
| `backend/` | Serveur Python (voir ci-dessus). Point d'entrée : `backend/app.py`. |
| `frontend/` | `index.html`, `styles.css` et les modules JS (voir §6). Servis sous `/static/`. |
| `maps/` | Map active `track.json` + `last_course.txt` (nom de la dernière course chargée). |
| `courses/` | Bibliothèque des maps nommées, un `<nom>.json` par course. |
| `launchers/` | Lanceurs Windows (`.vbs` / `.bat` → `launch.ps1`) et macOS (`.command`). |
| `tools/` | `test_mqtt.py` : test de connexion au broker, indépendant du serveur. |
| `docs/` | Cette documentation. |
| `logs/` | `debug.log` (généré, ignoré par git). |

`maps/` et `courses/` sont séparés pour qu'une course nommée « track » ou « last_course » ne puisse pas écraser l'état actif.

## 3. MQTT : ce qu'on reçoit (subscribe)

Convention Hyperdrive :

- `Anki/<Domaine>/U/<id>/S/...` = état (State)
- `Anki/<Domaine>/U/<id>/E/...` = événement (Event)
- `Anki/<Domaine>/U/<id>/I/<callerId>` = intent (commande)

Abonnements de base (à chaque connexion) :

- `Anki/Hosts/U/+/E/#`, `Anki/Hosts/U/+/S/online`, `Anki/Hosts/U/+/S/discover`
- `Anki/Hosts/U/+/E/vehicle/discovered/+` : découverte d'un véhicule
- `Anki/Vehicles/U/+/S/online`, `Anki/Vehicles/U/+/S/status`
- `Anki/Vehicles/U/+/E/wheelDistance` : essentiel pour le mapping, la course et le test de latence
- `Anki/Vehicles/U/+/I/+` : intents des **autres** clients, pour détecter les conflits

Par véhicule connu : `S/onTrack`, `S/battery/level`, `E/#`. Un abonnement global `…/S/#` est volontairement évité : la batterie publie trop souvent et le broker coupait la connexion.

`wheelDistance` vaut `{ "left": float, "right": float }`, la distance parcourue depuis le trait précédent :

- `right < left` : virage à droite
- `left < right` : virage à gauche
- valeurs proches : ligne droite

## 4. MQTT : ce qu'on publie (intents)

Le caller ID est généré au démarrage (`rc-xxxxxxxx`) et affiché dans l'UI.

| Intent | Topic | Payload |
|---|---|---|
| discover | `Anki/Hosts/U/I/{callerId}` et `Anki/Hosts/U/{hostId}/I/{callerId}` | `{"type":"discover","payload":{"value":bool}}` |
| connect | `Anki/Vehicles/U/{id}/I/{callerId}` | `{"type":"connect","payload":{"value":bool}}` |
| speed | idem | `{"type":"speed","payload":{"velocity":0..1000,"acceleration":int}}` |
| lane | idem | `{"type":"lane","payload":{"velocity","acceleration","offset"(±68)[,"offsetFromCenter"]}}` |
| cancelLane | idem | `{"type":"cancelLane","payload":{"value":true}}` |
| lights | idem | `{"type":"lights","payload":{<canal>:{effect,start,end,frequency}}}` |
| speedSubscription (killswitch) | idem | `{"type":"speedSubscription","payload":{"topic":"RemoteControl/<ns>/E/vehicles/panic/#","subscribe":true}}` |
| événement panic | `RemoteControl/<ns>/E/vehicles/panic/<source>` | `{"type":"speed","payload":{"velocity":0,"acceleration":2000}}` (aussi Last Will, source `lwt`) |

- Canaux : `frontGreen`, `frontRed`, `tail`, `engineRed`, `engineGreen`, `engineBlue`.
- Effets : `off`, `steady`, `fade`, `pulse`, `flash`, `strobe`.
- Presets (`lights.py`) : `off`, `green`, `red`, `blue`, `police`, `tailFlash` (queue en flash), `strobe`.

**Hold** (case à cocher du cockpit) : le bridge republie la dernière vitesse mémorisée à 1–10 Hz (3 Hz par défaut), et les feux tous les 6 ticks. Les changements de voie ne sont jamais republiés.

**Assert / Sync** : renvoie connect + vitesse + voie + feux mémorisés, pour reprendre la main sur le broker partagé.

**Conflits** : un intent d'un autre callerId sur une de nos voitures, qui contredit notre consigne (vitesse ±15, voie ±2, feux, déconnexion), déclenche l'événement `intentConflict`. Il s'affiche en bannière dans le cockpit pendant environ 4 s. On voit le callerId, pas la personne.

## 5. HTTP / WebSocket (UI ↔ Flask)

Les erreurs renvoient `{"ok": false, "error": "..."}` avec le code HTTP 400. Les routes `/api/track/*` et les commandes de vitesse, voie et STOP renvoient aussi `track` (snapshot de la piste).

| Méthode | Route | Rôle |
|---|---|---|
| GET | `/api/state` | snapshot global (MQTT, véhicules, Hold, conflits, piste) — interrogé toutes les 2,5 s en secours du WS |
| GET | `/api/meta` | canaux, effets, presets de feux + valeurs par défaut du broker |
| POST | `/api/broker/connect` · `/disconnect` | `{brokerHost, brokerPort, hostId, mqttUsername, mqttPassword, force}` |
| GET | `/api/broker/ping` | broker joignable en TCP ? |
| POST | `/api/discover` | `{enable}` |
| POST | `/api/vehicles/manual` | ajout d'un ID à la main |
| POST | `/api/vehicles/<id>/connect` · `speed` · `lane` · `cancel-lane` · `lights` · `panic` · `assert` · `hold` | commandes véhicule |
| POST | `/api/hold/hz` | fréquence du Hold |
| POST | `/api/killswitch` | `{source}` : publie l'événement panic (STOP ALL) |
| POST | `/api/track/latency` | test de latence |
| POST | `/api/track/mapping/start` · `/stop` | mapping |
| POST | `/api/track/start-segment` · `segment-speed` · `segment-turn` · `part-count` · `rebuild` | réglages de la map (`segment-turn` = corriger droit/gauche/droite) |
| POST | `/api/track/segment-obstacle` | `{index, side: left\|right\|none}` : obstacle au milieu du bout |
| POST | `/api/track/race/settings` | `{straightMaxSpeed, turnSpeed, preturnSpeed, lookaheadSegments}` (champs optionnels) |
| POST | `/api/track/race/start` · `/stop` | course auto |
| GET / POST | `/api/track/courses`, `/courses/save` · `load` · `delete` | bibliothèque |
| GET / POST | `/api/debug/info` · `client` · `clear` · `snapshot` | journal de debug |

WebSocket `/ws`, Flask → UI, messages `{"type": ..., ...}` :

- `hello` (avec le snapshot)
- `mqttConnected`, `mqttDisconnected`, `mqttError`, `mqttOut`, `subscription`, `scanning`
- `vehicleDiscovered`, `vehicleUpdate`, `wheelDistance`
- `holdChanged`, `holdHzSet`, `holdTick`, `assertControl`, `intentConflict`
- `mappingStarted`, `mappingSkippedFirst`, `mappingProgress`, `mappingLapClosed`, `mappingComplete`, `mappingCelebrate`, `mappingStopped`, `mappingCleared`, `partCountSet`
- `latencyStarted`, `latencyResult`
- `raceStarted`, `raceStopped`, `mapPosition`, `raceLights`, `raceSpeedsSet`
- `mapUpdated`, `mapStartSegment`, `courseSaved`, `courseLoaded`, `courseDeleted`
- `manualOverride` : une commande cockpit a coupé la course, le mapping ou la latence

Le front sert ses fichiers avec `Cache-Control: no-cache` : après une mise à jour, un simple rechargement suffit, sans paramètre de cache-bust.

## 6. Interface (frontend/)

Trois vues : **Pilotage** (cockpits A/B + circuit), **Course** (chrono, maps, course auto) et **Config** (garage, profils, broker, debug).

| Module | Rôle |
|---|---|
| `main.js` | point d'entrée : navigation entre vues, boutons globaux, `boot()` |
| `state.js` | état partagé + constantes (profils intégrés, presets de feux) |
| `ui.js` | `$`, toasts, journaux, champs protégés pendant la saisie (le poll n'écrase pas un slider qu'on manipule) |
| `api.js` | `api()`, `post()`, `vehiclePost()`, `dbg()` |
| `connection.js` | `applySnapshot`, WebSocket (une table de handlers par type d'événement), poll, connexion MQTT auto, Hold Hz |
| `cockpit.js` | pistes A/B, garage, télémétrie, vitesse, voie, feux, Hold, STOP, profils (`localStorage`) |
| `keyboard.js` | WASD maintenu (W/S vitesse, A/D voie), Espace = défauts (700 mm/s, voie 0), 1/2 = piste |
| `track.js` | circuit SVG, mapping, maps nommées, réglages et lancement de la course auto |
| `chrono.js` | chronomètre manuel (Départ / Tour / Fin / Reset), local uniquement |

Le navigateur garde dans `localStorage` les véhicules assignés aux pistes A/B et les profils personnalisés.

## 7. Mapping de piste (`track_map.py`) — piste officielle Anki Overdrive

Sur la piste officielle, le véhicule publie un trait `wheelDistance` à chaque jonction de pièce : **1 trait = 1 pièce**. Exception : la pièce départ/arrivée donne 2 traits, ~32 cm puis ~22/22.

Mesures relevées au lab (1ᵉʳ décembre) :

| Pièce | L/R typique |
|---|---|
| Droite | ≈ 55/55 |
| Virage | écart relatif \|L−R\|/moy. de 0,13 à 0,73 (R < L = virage à droite) |
| Ligne de départ | 22/22, toujours la même et unique sur la piste |

Algorithme :

1. La première mesure après « Mapper » est ignorée (souvent un message MQTT retenu).
2. **Tour 1** :
   - `partCount = 0` (**auto**, par défaut) : le tour se ferme au 2ᵉ passage sur la ligne de départ. Le tour est recadré pour que le bout 0 soit la pièce juste après la ligne.
   - `partCount = N` : le tour se ferme après exactement N traits.
3. **Tour 2** : N mesures, comparées une à une au tour 1 (confiance 0–1, `matched`), puis fusion (moyenne L/R).
4. **Classification par longueurs de pièces** (sur le tour entier, plus de seuil trait par trait) :
   - la ligne 22/22 et le trait ~33 cm qui la précède forment la pièce START ;
   - chaque autre trait (roue G, roue D) prend la pièce officielle la plus proche : droit ≈ 55/55, virage droite, virage gauche ;
   - un virage est un quart de cercle. Sur une voie donnée, virage D + virage G ≈ 86 cm (π × 27,5) et l'écart roue extérieure / intérieure est le même. Seuls inconnus : la voie et cet écart, ajustés sur tout le tour (`map.classification`).
   - `trackID` (MQTT `E/track`) n'est plus qu'une annotation (`pieceKind`).
4 bis. **Traits perdus** : le host perd parfois un trait, surtout dans une suite de virages identiques. Sur les essais du lab, le même circuit donnait 3, 2 ou 1 virage dans le bloc du milieu. Si le bilan n'atteint pas ±4 quarts (ou 0), on ajoute le minimum de virages (3 max) à l'endroit qui referme le mieux le tracé (`inferred: true`, pointillés « déduit » dans l'UI, `map.inferredPieces`). Une carte avec pièces déduites doit être confirmée par un 2ᵉ tour avant l'arrêt du mapping. Rejoués, les tests 3, 4, 5 et 7 donnent tous le même circuit : 7 D / 3 G, 2 croisements, écart de fermeture ≈ 5 cm.
5. **Dessin idéalisé** : un droit garde sa longueur mesurée ; un virage est une pièce officielle de 90° (rayon 28 cm, arc ≈ 44 cm, comme mesuré). L'écart de fermeture éventuel est réparti le long du tracé.
6. **Bilan** `turnSummary` : une boucle fermée fait ±4 quarts de tour nets (0 pour un circuit en 8). Sinon l'UI affiche ⚠.
7. **Correction manuelle** : `POST /api/track/segment-turn {index, turn: straight|left|right|auto}`. Le bout est marqué `turnLocked` et « Recalculer » le conserve.
8. Fin : stop + strobe de 5 s, puis on propose un nom pour sauvegarder la map dans `courses/`.

Pourquoi un modèle « pièces officielles » : sur les mêmes pièces, l'odométrie L−R varie trop d'un tour à l'autre. Sur deux tours enregistrés, le virage total mesuré valait 360° puis 180°, donc on ne peut pas en déduire l'angle exact. La distinction droit/virage, elle, est stable. Les anciennes maps (modèle « papier ») sont redessinées automatiquement au chargement.

Le bridge note dans `debug.log` chaque nouveau topic véhicule (`nouveau topic véhicule`) avec un exemple de payload. Le but : repérer si le host publie aussi l'ID de pièce Anki (`roadPieceId`), qui permettrait un mapping exact.

Un clic sur un segment du SVG le définit comme segment de départ et ouvre la popup de correction.

## 8. Course automatique

Le profil de vitesse est **calculé une fois** à partir de la map et de quatre réglages (vitesses de 0 à 1000) :

- **droits** : `straightMaxSpeed` ;
- **bout(s) avant virage** (`lookaheadSegments` = 0–3 bouts droits) : `preturnSpeed` ;
- **virages** (bouts consécutifs tournant dans le même sens) : `turnSpeed`, fixe, sans accélération dans le virage.

À chaque `wheelDistance`, le trait est reconnu par longueurs (droit / virage D / G) puis placé sur la map : le type de pièce prime, la proximité (bout suivant, +2, +3) départage, et un virage déduit peut être sauté sans pénalité. La voiture reçoit la vitesse d'entrée du bout suivant. Si le trait est celui de la ligne de départ (22/22), la position est **recalée** sur ce bout (`mapPosition.resynced`), ce qui corrige un trait perdu ou un mauvais segment de départ une fois par tour.

Commandes envoyées :

- décélération : accélération 2000 et feux `tailFlash` ;
- accélération : 1600 (droit) / 1000 (virage) et strobe sans feux arrière ;
- STOP de course : feux éteints + panic.

Le champ « vitesse max » par segment (réglages avancés) n'est qu'une annotation affichée dans la popup : il **n'influence pas** le profil de course.

**Évitement d'obstacles** : un clic sur un bout puis « Obstacle ◀ Gauche / Droite ▶ » enregistre `segments[i].obstacle`. L'obstacle est au milieu du bout, côté gauche ou droit **dans le sens de circulation**. Il est sauvegardé avec la course et dessiné en triangle rouge. En course, dès que la voiture entre dans le bout qui précède l'obstacle (ou dans le bout de l'obstacle si ce trait a été manqué), `avoidance_plan` renvoie le côté opposé. Le bridge envoie alors un intent `lane` vers la voie extrême de ce côté (offset −68 = gauche, +68 = droite, comme le cockpit), une seule fois par changement. Dès que la voiture entre dans le bout **suivant** l'obstacle (et qu'aucun autre obstacle n'est devant), elle revient à sa voie de départ. Chaque changement est envoyé comme un **déplacement depuis la position actuelle** (`offsetFromCenter: 0`, `offset` = cible − position, borné à ±100) : le host considère `offsetFromCenter` (0 par défaut) comme la position actuelle, donc un simple « offset 0 » ne ramenait pas la voiture au centre. Événement WS `avoidance` (`action: avoid | center`), `mapPosition.avoid`.

**Priorité au cockpit** : toute commande manuelle (STOP, vitesse, voie) appelle `yield_to_manual`, qui coupe la course, le mapping et le test de latence de ce véhicule.

## 9. Journal de course (`logs/debug.log`, `"source": "race"`)

- `RACE START` : configuration (révision git, vitesses, profil, carte, Hold) + état de la voiture.
- `trait` : une ligne par mesure, comparée à la map (ratio, `matched`, drapeau de trait perdu ou parasite).
- `CMD vitesse` / `CMD feux` : consignes envoyées (les renvois identiques du Hold sont seulement comptés).
- `CAR état` : changements d'état de la voiture.
- `CONFLIT D'INTENTION` : un autre client commande la même voiture.
- `RACE STOP` : raison, durée, pourcentage de traits cohérents, résumé.

## 10. Pièges du lab

- Il faut être sur le Wi‑Fi `hyperdrive` pour joindre 10.42.0.1. Ce réseau n'a pas d'accès Internet.
- `wheelDistance` n'arrive qu'aux traits : il n'y a pas de position continue.
- Deux clients qui publient des intents se marchent dessus : Hold et Assert aident, mais un STOP n'empêche pas un autre client de continuer.
- La piste A est la principale pour le mapping et la course ; B sert au second véhicule.

## 11. Glossaire

| Terme | Sens |
|---|---|
| Intent | commande MQTT publiée par le remote |
| State `S/` / Event `E/` | état courant / événement (ex. `wheelDistance`) |
| Caller ID | identifiant de cette instance du remote |
| Piste A/B | emplacements de l'UI (2 voitures pilotées au maximum) |
| Bout / segment | portion de piste entre deux mesures `wheelDistance` |
| `partCount` | nombre de bouts attendus (1–50) |
| Hold | republication périodique de la vitesse |
| Assert | republication du dernier état de contrôle voulu |
