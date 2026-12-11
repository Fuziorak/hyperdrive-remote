# Rapport — Hyperdrive Remote (Projet 2, Event-Driven Architecture)

Dec 11, 2026 · @Paul

## Résumé

Hyperdrive Remote est une télécommande web pour voitures Anki Overdrive. Elle passe uniquement par le broker MQTT du lab : elle pilote jusqu'à deux voitures, cartographie la piste officielle, enchaîne des tours automatiq§ues, évite des obstacles et peut tout arrêter par un seul événement MQTT.

Ce qui est livré :

- **Pilotage** vitesse, voie et feux d'une ou deux voitures (pistes A et B), au clic ou au clavier (WASD).
- **Découverte dynamique** des voitures par les événements du host : aucun ID de voiture codé en dur.
- **Cartographie** de la piste à partir des événements `wheelDistance`, avec reconnaissance des pièces par leur longueur.
- **Course automatique** : profil de vitesse précalculé (droits / avant virage / virages), recalage à chaque passage sur la ligne de départ.
- **Évitement d'obstacles** : un obstacle posé sur un bout dans l'interface fait changer la voiture de voie, puis la ramène au centre.
- **Killswitch événementiel** (idée du prof) : bouton STOP ALL, programme indépendant `tools/killswitch.py` et Last Will MQTT si le serveur tombe.

État : pilotage, mapping, course et évitement ont tourné sur la piste du lab le 11 décembre 2026. Deux points restent à valider sur place : le retour au centre après évitement (corrigé ensuite) et l'arrêt par le host seul quand le serveur est coupé.

## Attentes du cours et conformité

Le projet remplit 8 des 13 attentes relevées ; 3 sont partielles et 2 restent à valider au lab. Les attentes viennent de trois sources : les slides « Remote-Control, next step » (p. 2, 10, 11), le README de l'API Hyperdrive et les notes de cours des 17.11 et 1.12.

| Attente | Source | Réponse du projet | Statut |
| --- | --- | --- | --- |
| Programme qui contrôle la vitesse et les feux | Slides p. 2 | Cockpit par voiture : vitesse, accélération, voie, feux (6 canaux, presets) | Fait |
| Course : faire des tours le plus vite possible | Slides p. 2 | Course automatique sur carte, profil de vitesse réglable, chronomètre | Fait |
| Contrôler une ou plusieurs voitures | Slides p. 2 | Deux pistes A et B, cockpits séparés, STOP ALL | Fait |
| Connexion RC ↔ host événementielle | Slides p. 2 | Tout passe par MQTT ; course, mapping et UI réagissent aux événements. Les commandes courantes restent des intents adressés à une voiture | Partiel |
| Pas de couplage fort | Slides p. 2 | Aucun appel direct au host ; plusieurs consommateurs d'un même événement (host + serveur) | Fait |
| Pas d'abonnements codés en dur | Slides p. 2 | Abonnements par voiture créés à la découverte ; aucun ID en dur | Fait |
| Un orchestrateur qui fait les abonnements « pour vous » | Slides p. 2 | `MqttBridge` crée les abonnements, dont l'abonnement dynamique `speedSubscription` du killswitch ; vitesse, voie et feux n'utilisent pas encore ce mécanisme | Partiel |
| Emergency Stop : un événement MQTT qui met la vitesse à 0 | Notes 1.12 (idée du prof) | Killswitch : topic panic, bouton STOP ALL, `tools/killswitch.py`, Last Will | À valider au lab |
| Éviter des obstacles en changeant de voie | Notes 1.12 | Obstacle gauche/droite par bout, changement de voie avant, retour au centre après | À valider au lab |
| Détecter les virages par la différence entre roues | Notes 17.11 | Utilisé d'abord, puis remplacé par la longueur des pièces officielles | Fait |
| Mesurer le délai entre le trait et l'ordre MQTT | Notes 17.11 | Test « Latence » : accélération maximale puis arrêt au premier trait ; mesure à reporter | Partiel |
| Une seule voiture par piste | Slides p. 11 | Course et mapping sur la piste A ; conflits d'intents détectés et signalés | Fait |
| Travail en groupe | Slides p. 10 | Trois auteurs sur le dépôt (Paul, Joshua, Ludovic) | Fait |

## Architecture événementielle

Le serveur `app.py` est le seul client MQTT de l'application. Sa classe `MqttBridge` joue le rôle d'orchestrateur demandé par le cours : elle découvre les voitures, crée leurs abonnements et publie les intents.

&#91;embedded content: Architecture · interface, serveur, broker, host, voitures\]

Trois choix rattachent ce schéma au cours :

- **Aucun abonnement fixe.** Au départ, le serveur n'écoute que des filtres génériques en `+` (host, découverte, `wheelDistance`, `track`, intents des autres clients, killswitch). Les topics propres à une voiture sont ajoutés quand elle est découverte, puis rejoués après une reconnexion.
- **Couplage faible.** L'interface, le serveur, le host et `tools/killswitch.py` ne se connaissent pas : ils échangent des messages via le broker. Un même événement panic est consommé à la fois par le host et par le serveur.
- **Logique pilotée par les événements.** Mapping, course, évitement et télémétrie réagissent aux événements `wheelDistance`, `track` et `speed` reçus du host ; il n'y a aucune boucle de pilotage minutée, sauf le Hold optionnel.

## Pilotage des véhicules

Chaque commande de l'interface devient un intent MQTT au format du README Hyperdrive, publié sur `Anki/Vehicles/U/{id}/I/{callerId}`.

- **Découverte** : au démarrage, le serveur publie `discover` sur `Anki/Hosts/U/I/{callerId}`. Chaque voiture annoncée sur `E/vehicle/discovered/{id}` apparaît dans le garage, puis on l'assigne à la piste A ou B.
- **Commandes** : `connect`, `speed` (vitesse 0–1000, accélération 0–2000), `lane` (offset −68 à +68), `cancelLane`, `lights` (6 canaux, 6 effets, presets police, strobe, tailFlash…).
- **Clavier** : W/S vitesse, A/D voie, Espace = valeurs par défaut, 1/2 = piste A/B.
- **Hold** : le broker est partagé par toute la classe. Le serveur peut donc republier la dernière vitesse à 1–10 Hz (3 Hz par défaut) pour garder la main.
- **Conflits d'intents** : le serveur écoute `Anki/Vehicles/U/+/I/+`. Un intent d'un autre callerId qui contredit notre consigne déclenche une bannière dans le cockpit, avec le callerId fautif.
- **Télémétrie** : statut, batterie, vitesse et historique de vitesse sur 90 s, mis à jour par les événements `S/` et `E/` de chaque voiture.

L'interface ne parle jamais au broker directement : elle envoie des requêtes HTTP au serveur et reçoit ses événements par WebSocket.

## Killswitch : arrêt d'urgence événementiel

Le killswitch met en œuvre l'idée du prof notée le 1.12 : « un événement MQTT qui passe la vitesse à 0 ». C'est aussi l'usage prévu par le README Hyperdrive : un `speedSubscription` sur `RemoteControl/+/E/vehicles/panic/#`.

&#91;embedded content: Killswitch · 3 sources, 1 topic, 2 consommateurs\]

**Armement.** Au premier intent envoyé à une voiture, `MqttBridge` publie pour elle un intent `speedSubscription` vers le topic panic. Le host confirme sur `S/DIT/speedSubscription`, et l'interface l'affiche (« killswitch armé »). L'armement est refait à chaque nouvelle session MQTT.

**Déclenchement.** Les trois sources publient le même message, `{"type":"speed","payload":{"velocity":0,"acceleration":2000}}`. Le host l'applique à chaque voiture armée, sans passer par notre serveur.

Pourquoi c'est de l'event-driven au sens du cours :

- **Découplage** : la source ne connaît ni les voitures ni leurs IDs. Elle publie un seul événement, et le host fait le lien.
- **Abonnement dynamique** : le lien entre l'événement et la vitesse est créé à l'exécution par un intent, et non codé en dur.
- **Sécurité même en cas de panne** : si `app.py` plante, le broker publie lui-même le Last Will et la voiture s'arrête.
- **Plusieurs consommateurs** : le host arrête la voiture et le serveur remet son propre état à zéro, à partir du même événement.

Point ouvert : on ne sait pas encore si le host attend l'intent complet sur le topic panic ou seulement son `payload`. L'envoi direct de speed 0 par `app.py` couvre ce doute tant que le serveur tourne ; le test sans serveur doit trancher.

## Mapping de la piste officielle

La carte se construit uniquement à partir des événements `E/wheelDistance` : la voiture publie, à chaque jonction de pièce, la distance parcourue par sa roue gauche et sa roue droite. Sur les quatre essais rejoués, la méthode retrouve le même circuit (7 virages à droite, 3 à gauche) avec un écart de fermeture d'environ 5 cm.

Déroulement :

1. La voiture roule à 500 sur la piste A. Le tour se ferme automatiquement au deuxième passage sur la ligne de départ, repérable par sa signature unique : un trait d'environ 33 cm suivi d'un trait 22/22.
2. **Reconnaissance par longueur** : chaque trait est comparé aux pièces officielles. Un droit mesure environ 55/55 cm ; un virage est un quart de cercle, et sur une même voie un virage droite plus un virage gauche font environ 86 cm (π × 27,5 cm). Seuls la voie et l'écart entre roues sont ajustés, sur le tour entier.
3. **Traits perdus** : le host perd parfois un trait, surtout dans une suite de virages identiques. Si le bilan des virages n'atteint pas 360°, le programme ajoute le minimum de virages manquants (3 au plus) là où le tracé se referme le mieux, les marque « déduit » et confirme sur un tour supplémentaire.
4. **Dessin** : droits à leur longueur mesurée, virages en arcs de 90°. Les croisements sont détectés sur le tracé.
5. **Correction manuelle** : un clic sur un bout permet de forcer droit, gauche, droite ou croisement.

La première version suivait l'approche des notes du 17.11 : une ligne au feutre, des traits perpendiculaires et l'écart de vitesse des roues pour détecter les virages. Sur la piste officielle, cet écart variait trop d'un tour à l'autre (360° sur un tour, 180° sur le suivant), d'où le passage aux longueurs de pièces.

| Essai | Traits par tour | Avant (écart des roues) | Après (longueurs) |
| --- | --- | --- | --- |
| Test 3 | 17 | 7 D / 3 G | 7 D / 3 G, aucun virage déduit |
| Test 4 | 16 | 6 D / 3 G, boucle ouverte | 7 D / 3 G, 1 virage déduit |
| Test 5 | 15 | 5 D / 3 G, boucle ouverte | 7 D / 3 G, 2 virages déduits |
| Test 7 | 16 | 6 D / 3 G, écart 222 cm | 7 D / 3 G, 1 virage déduit, écart 5 cm |

## Course automatique et latence

La course est pilotée par les événements : chaque `wheelDistance` reçu fait avancer la voiture d'un bout sur la carte et déclenche la vitesse d'entrée du bout suivant. C'est la réponse directe à l'objectif « faire des tours le plus vite possible ».

- **Profil de vitesse** calculé une fois à partir de la carte et de quatre réglages : vitesse des droits (1000 par défaut), des virages (300), du ou des bouts avant un virage (300) et nombre de ces bouts (0 à 3).
- **Commandes** : accélération 2000 pour freiner (feux arrière en flash), 1600 en droit ou 1000 en virage pour relancer (strobe).
- **Localisation** : chaque trait est reconnu par sa longueur (droit, virage droite, virage gauche) puis placé sur la carte. Le type de pièce compte plus que la proximité, et un virage déduit peut être sauté. Au passage sur la ligne de départ, la position est recalée, ce qui rattrape un trait perdu une fois par tour.
- **Chronomètre** manuel (Départ / Tour / Fin) : temps par tour, meilleur tour et écart au meilleur tour précédent.
- **Journal de course** dans `logs/debug.log` : configuration, chaque trait comparé à la carte, commandes envoyées, conflits.

**Latence** (notes du 17.11) : le bouton « Latence » lance la voiture à pleine vitesse et l'arrête au premier `wheelDistance` reçu. Le serveur mesure le temps entre la commande et ce trait et l'affiche dans l'interface. Aucune valeur n'est encore consignée dans les journaux : la mesure est à faire au lab et à reporter ici.

## Évitement d'obstacles

Un obstacle se pose sur la carte en deux clics et la voiture le contourne en course : elle change de voie un bout avant, puis revient au centre un bout après. Cette fonction répond à l'idée de projet notée le 1.12.

1. **Placement** : clic sur un bout de la carte, puis « Obstacle ◀ Gauche » ou « Droite ▶ ». L'obstacle est au milieu du bout, du côté choisi dans le sens de circulation. Il apparaît en triangle rouge et est sauvegardé avec la carte.
2. **Déclenchement** : quand la voiture entre dans le bout qui précède l'obstacle, le serveur publie un intent `lane` vers la voie extrême opposée (68 mm du centre).
3. **Retour** : quand elle entre dans le bout suivant l'obstacle, et s'il n'y a pas d'autre obstacle devant, elle refait le changement de voie dans l'autre sens.

Le premier essai au lab, le 11 décembre 2026, a montré que l'évitement fonctionne mais que le retour au centre échouait. Le host traite `offsetFromCenter` (0 par défaut) comme la position actuelle de la voiture : un ordre « aller à 0 » ne la faisait pas bouger. Chaque changement de voie est désormais envoyé comme un déplacement depuis la position actuelle (−68 puis +68). Ce correctif reste à valider sur la piste.

Limites :

- l'évitement ne marche qu'en course automatique, seul mode où la position de la voiture sur la carte est connue ;
- le « centre » est la voie sur laquelle la voiture démarre la course ;
- un déplacement est borné à ±100 : deux obstacles consécutifs de côtés opposés amènent la voiture à +32 au lieu de +68, du bon côté quand même.

## Tests et résultats

Toutes les fonctions ont été testées hors piste, et la plupart sur la piste du lab ; deux restent à confirmer sur la piste.

| Test | Où | Résultat |
| --- | --- | --- |
| Pilotage vitesse, voie, feux, Hold | Lab | OK |
| Mapping par longueurs, 4 essais rejoués | Hors piste, sur les journaux réels | Même circuit à chaque fois, écart de fermeture d'environ 5 cm |
| Course automatique sur carte | Lab | Positions cohérentes tour après tour, recalage sur la ligne de départ |
| Killswitch avec un client MQTT simulé | Hors piste | Armement publié, arrêt sur un panic externe, écho ignoré, confirmation `DIT` reçue |
| Routes `/api/killswitch` et `/api/track/segment-obstacle` | Hors piste | OK ; publication refusée proprement sans broker |
| Évitement simulé sur l'essai Test 3, 3 obstacles | Hors piste | Changement de voie et retour au centre aux bons bouts, à chaque tour |
| Évitement sur la piste, 11 décembre 2026 | Lab | La voiture évite l'obstacle mais ne revient pas au centre ; correctif écrit |
| Killswitch avec le serveur arrêté (Last Will) | Lab | À faire |
| Retour au centre après le correctif | Lab | À faire |

## Écarts restants et prochaines étapes

L'écart principal avec le cours : seul le killswitch utilise le modèle « fournisseur d'intents dynamique » (`*Subscription`) des slides. Vitesse, voie et feux restent des intents envoyés directement à une voiture.

- [ ] **Généraliser les abonnements dynamiques** : publier pour chaque voiture `speedSubscription`, `laneSubscription` et `lightsSubscription` sur `RemoteControl/hyperdrive-remote/E/vehicles/{speed,laneChange,lights}/{id}`, puis faire publier à l'interface des événements au lieu d'intents. C'est exactement l'exemple du README Hyperdrive ; le mécanisme existe déjà pour le killswitch.
- [ ] **Valider le killswitch sans le serveur** : arrêter `app.py` pendant que la voiture roule (le Last Will doit l'arrêter), puis lancer `python tools/killswitch.py` avec le serveur éteint. Confirmer que le host accepte l'intent complet sur le topic panic, ou seulement son payload.
- [ ] **Valider le retour au centre** après évitement avec les déplacements relatifs, puis commiter le correctif.
- [ ] **Mesurer la latence** au lab et l'ajouter à ce rapport.
- [ ] **Course à deux voitures** : seulement sur deux pistes différentes (règle du cours) ; aujourd'hui la course et le mapping ne tournent que sur la piste A.

Note : le fichier `orchestrator.py` des premières versions a été fusionné dans `backend/mqtt_bridge.py` lors de la réorganisation. La classe `MqttBridge` tient donc le rôle d'orchestrateur demandé par le cours.

## Annexes

### Topics MQTT utilisés

| Topic | Sens | Rôle |
| --- | --- | --- |
| `Anki/Hosts/U/hyperdrive/I/{callerId}` | Publié | `discover` |
| `Anki/Hosts/U/hyperdrive/E/vehicle/discovered/#` | Écouté | Arrivée d'une voiture |
| `Anki/Vehicles/U/{id}/I/{callerId}` | Publié | `connect`, `speed`, `lane`, `cancelLane`, `lights`, `speedSubscription` |
| `Anki/Vehicles/U/{id}/S/#` et `E/#` | Écouté | État, batterie, vitesse, `wheelDistance`, `track` |
| `Anki/Vehicles/U/{id}/S/DIT/speedSubscription` | Écouté | Confirmation que le killswitch est armé |
| `Anki/Vehicles/U/+/I/+` | Écouté | Détection des conflits avec d'autres clients |
| `RemoteControl/hyperdrive-remote/E/vehicles/panic/#` | Publié et écouté | Killswitch : STOP ALL, `tools/killswitch.py`, Last Will (`.../panic/lwt`) |

### API HTTP du serveur (extrait)

| Route | Effet |
| --- | --- |
| `POST /api/killswitch` | Publie l'événement panic et arrête tout |
| `POST /api/track/segment-obstacle` | Pose ou retire un obstacle (`index`, `side` : left, right ou none) |
| `POST /api/track/mapping/start` | Lance le mapping à 500 |
| `POST /api/track/race/start` | Lance la course sur la carte |
| `WS /ws` | Flux d'événements vers l'interface |

### Lancement au lab

1. Se connecter au Wi‑Fi `hyperdrive` (broker 10.42.0.1:1883).
2. Lancer `launchers/Launch Hyperdrive Apple.command` (ou `python backend/app.py` dans le venv), puis ouvrir http://localhost:5050.
3. Cliquer « Connecter », lancer la découverte, assigner une voiture à la piste A.
4. Onglet Course : mapping, puis course. Le bouton rouge STOP ALL, en haut à droite, déclenche le killswitch.
