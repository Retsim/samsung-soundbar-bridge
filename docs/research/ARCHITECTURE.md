# Architectures d'intégration — Samsung HW-K450, Home Assistant, Music Assistant

**But** : proposer une architecture locale, légère et fiable pour :

1. piloter la HW-K450 (sources **D.IN**, Bluetooth/A2DP, power, volume, mute, transport) ;
2. diffuser de la musique depuis **Music Assistant** (Spotify) sans téléphone ;
3. revenir simplement au son de la TV (**D.IN**) ;
4. réutiliser BlueZ, PipeWire/PulseAudio et Sendspin plutôt que réimplémenter Bluetooth ou Spotify.

Ce document s'appuie sur les faits établis dans [`PROTOCOL.md`](PROTOCOL.md) et [`FINDINGS.md`](FINDINGS.md). Les éléments non vérifiés sur la barre sont signalés.

---

## 1. Contraintes issues de l'analyse

| Fait | Conséquence architecturale |
|---|---|
| Contrôle en **SPP/RFCOMM**, UUID `00001101…`, canaux 1/2 en repli, sans auth applicative | Un socket RFCOMM Linux suffit ; BlueZ gère l'appairage/ACL. |
| Audio en **A2DP standard**, canal séparé du SPP | Réutiliser BlueZ + pipewire/pulseaudio ; rien à coder pour le codec. |
| D.IN = source **1** ; Mobile/A2DP = source **6** | Un simple ordre SPP `FF 0B 02 67 01/06` pilote la bascule. |
| Aucun volume absolu SPP ; volume A2DP via `STREAM_MUSIC` ; mute toggle + requête d'état | En mode Spotify, utiliser le volume A2DP (côté PipeWire/PulseAudio) ; en D.IN, volume relatif ±1 avec relecture. |
| L'app laisse A2DP connecté lors d'un changement de source | On peut viser « A2DP connecté à vide + D.IN » pour éviter les reconnexions ; **à confirmer**. |
| La reconnexion A2DP/ACL peut basculer la barre en Bluetooth | L'orchestrateur doit re-sélectionner D.IN après une reconnexion si le mode « TV » est actif. |
| `POWER` sert de demande d'extinction ; pas de commande d'allumage | Le réveil se fait par reconnexion ACL/A2DP ; `POWER` réservé à une action explicite. |
| SPP et A2DP sont deux profils du même adaptateur | Un adaptateur Bluetooth classique unique suffit pour une barre ; prévoir un adaptateur dédié. |
| Sendspin BT Bridge gère A2DP/BlueZ/MA mais **pas le SPP** | Le contrôle Samsung est la brique à ajouter (démon compagnon ou extension du pont). |

---

## 2. Vue d'ensemble recommandée

Deux niveaux sont proposés :

- **Cible à moyen terme (A)** : un runtime unifié sur un même hôte Linux, composé d'un moteur audio Sendspin/A2DP et d'un contrôleur SPP Samsung, avec une API d'orchestration et des entités Home Assistant.
- **Point de départ (B)** : le **Sendspin BT Bridge** existant pour l'audio, plus un **démon SPP compagnon** pour le contrôle, sur le même hôte. C'est l'option la plus rapide à valider et la plus sûre.

Dans les deux cas, l'architecture physique est la même : **un hôte Linux avec un adaptateur Bluetooth classique dédié**, relié au réseau local et à la barre.

```mermaid
flowchart LR
    subgraph HA["Home Assistant"]
        UI["Dashboard / automatisations"]
        HAInt["Intégration Music Assistant\n(media_player)"]
        Ctrl["Entités de contrôle Samsung\n(MQTT ou HACS)"]
    end

    subgraph Host["Hôte Linux (HAOS add-on, Debian, Docker...)"]
        MA["Music Assistant\n(Spotify → Sendspin)"]
        SP["Lecteur Sendspin\n(Sendspin BT Bridge ou client)"]
        PW["PipeWire / PulseAudio\n(sink A2DP + routage)"]
        SPP["Démon SPP Samsung\n(RFCOMM, trames FF GG LL OO)"]
        ORCH["Orchestrateur\n(TV ↔ Musique, état, reprise)"]
        BL["BlueZ\n(appairage, ACL, A2DP, RFCOMM)"]
        BT["Adaptateur Bluetooth USB\nBR/EDR dédié"]
    end

    BAR["Samsung HW-K450\nA2DP sink + SPP"]

    UI --> HAInt
    UI --> Ctrl
    HAInt --> MA
    MA -->|"Sendspin (LAN)"| SP
    SP -->|"PCM / FLAC / Opus"| PW
    PW -->|"A2DP source"| BL
    BL --> BT
    BT -->|"A2DP (audio)"| BAR
    BT <-->|"RFCOMM/SPP (commandes)"| BAR
    SPP <-->|"socket RFCOMM"| BL
    Ctrl <-->|"MQTT / REST"| ORCH
    ORCH <-->|"état / commandes"| SPP
    ORCH <-->|"pause / reprise / source MA"| MA
    ORCH <-->|"lecture / arrêt"| SP
```

**Principe clé** : le même adaptateur et la même connexion ACL portent deux canaux indépendants :

- **A2DP** : l'hôte est source, la barre est sink ; PipeWire/PulseAudio voit la barre comme un *sink* (souvent `bluez_output.<MAC>.1`) ;
- **SPP** : socket RFCOMM vers la barre ; les commandes Samsung sont échangées sans toucher au flux audio.

---

## 3. Composants et responsabilités

### 3.1 Hôte et matériel

| Élément | Recommandation | Remarques |
|---|---|---|
| Hôte | Raspberry Pi 4/5 (4 Go suffisent) ou mini-PC x86 fanless | Doit rester allumé pour Sendspin et SPP ; Ethernet de préférence. |
| Adaptateur Bluetooth | Dongle USB **Bluetooth Classic (BR/EDR)** dédié à la barre | Vérifier A2DP *source* + RFCOMM + SPP ; éviter de partager l'adaptateur avec d'autres usages critiques ; Wi-Fi/BT intégrés du Pi souvent limités. |
| Emplacement | Près de la barre / du salon | Le lien A2DP est le maillon le plus sensible ; un adaptateur USB sur rallonge peut améliorer la portée. |
| Alimentation | Hôte et barre sur le même secteur | La barre doit rester en veille/réseau BT accessible si l'on veut la réveiller par ACL. |
| ESP32 | Non nécessaire en v1 | Voir § 6.5. |

### 3.2 Pile audio

- **BlueZ** : appairage, confiance, ACL, A2DP, SPP. L'hôte et la barre doivent être appairés une fois (`bluetoothctl` ou agent d'appairage du pont).
- **PipeWire + WirePlumber** (ou **PulseAudio**, supporté par Sendspin BT Bridge) : expose la barre comme sink A2DP, route le flux Sendspin, gère le volume/mute du sink (volume A2DP absolu).
- **Sendspin** : transport audio entre Music Assistant et le lecteur. Le lecteur s'enregistre auprès de MA et apparaît comme `media_player` via l'intégration Music Assistant.
- **BlueALSA** (option) : remplace le serveur de son par des périphériques ALSA ; utile pour un système très minimal, moins intégré pour le routage et le pont existant.

### 3.3 Contrôleur SPP Samsung

Un petit démon (Python ou autre) qui :

- se connecte au SPP de la barre (SDP UUID `00001101…` ou canal 1 puis 2) en mode client RFCOMM ;
- maintient le socket ouvert tant que la barre est accessible ;
- sérialise les commandes et lit les réponses en continu ;
- expose une API locale (REST/Unix socket) ou MQTT :
  - `select_source("din" | "a2dp" | "hdmi" | "aux" | "usb")` ;
  - `power_off()` (commande `POWER`, sur action explicite) ;
  - `volume_step(±1)` + `get_volume()` ;
  - `toggle_mute()` / `get_mute()` ;
  - `get_state()` : source, volume, mute, BT power, modèle, statut A2DP/ACL ;
  - `ensure_source("din")` : vérifie la source via réponse/requête et renvoie la commande si besoin.
- implémente un **parseur de flux** qui reconnaît `FF GG LL OO` et consomme exactement le payload attendu par type (voir `PROTOCOL.md` § 4 et 7). Ne pas utiliser `LL` comme longueur de trame.
- gère les réponses non sollicitées (changement de source, extinction `08/01/00`, statut de lecture) et les events BlueZ (ACL/A2DP déconnecté).

**Choix d'implémentation Linux** :

1. **Socket RFCOMM brut** : `socket(AF_BLUETOOTH, SOCK_STREAM, BTPROTO_RFCOMM)` puis `connect((mac, channel))`. Le canal peut être découvert par SDP ; sinon tester 1 puis 2 comme l'application Android. C'est le plus simple et le plus proche du code Android.
2. **BlueZ Profile1 via D-Bus** : enregistrer un profil client avec l'UUID SPP et laisser BlueZ gérer la connexion RFCOMM ; plus intégré à BlueZ mais plus de code D-Bus.
3. Éviter les bibliothèques Python obsolètes (PyBluez) si possible ; le module `socket` standard suffit pour RFCOMM.

### 3.4 Orchestrateur TV ↔ Musique

C'est la brique qui rend l'usage « Spotify puis retour TV » confortable. Il connaît le mode courant (`TV` ou `MUSIC`) et les états A2DP/SPP. Il expose par exemple :

- un `select` HA « Mode salon » : `TV` / `Musique` ;
- un script ou bouton « Lancer Spotify » : réveille/assure A2DP + SPP, bascule la barre en `Mobile` (6), lance la lecture MA sur le lecteur Sendspin ;
- un script ou bouton « Revenir à la TV » : arrête/pause MA, envoie `D.IN` (1), laisse A2DP connecté à vide (ou le déconnecte selon la stratégie de veille).

**Séquence « Musique »** :

```text
1. Vérifier/ouvrir la connexion ACL + SPP (réveil éventuel par reconnexion A2DP/ACL).
2. Vérifier le profil A2DP ; le connecter si nécessaire (BlueZ/PipeWire).
3. Envoyer REQUEST_SWITCH_SOURCE(6) et attendre la réponse source=6 (ou timeout + relecture).
4. Démarrer/relancer la lecture Sendspin vers le sink A2DP ; le volume est réglé côté sink (A2DP).
5. Si la barre rebascule en Bluetooth lors d'une reconnexion, l'orchestrateur réassure la source 6.
```

**Séquence « TV »** :

```text
1. Mettre en pause/arrêter le lecteur Sendspin (le flux MA s'arrête).
2. Envoyer REQUEST_SWITCH_SOURCE(1) ; attendre la réponse source=1.
3. Politique de lien :
   - recommandé par défaut : garder A2DP et SPP connectés à vide (bascule TV instantanée, moins de reconnexions) ;
   - option veille : déconnecter A2DP après un délai, garder ou non le SPP selon la consommation/veille observée.
4. Après toute reconnexion ACL/A2DP en mode TV, renvoyer D.IN (1).
```

**Séquence « Power off »** (explicite uniquement) :

```text
1. Pause/arrêt du lecteur Sendspin.
2. Envoyer POWER (FF 0B 02 20 01).
3. Attendre la déconnexion / la trame 08/01/00 ; ne pas boucler sur POWER.
4. Pour rallumer : reconnecter ACL/A2DP (ou demander à l'utilisateur d'allumer la barre) ; vérifier la source et re-sélectionner D.IN ou Mobile.
```

### 3.5 Volume : stratégie selon la source

| Contexte | Méthode | Pourquoi |
|---|---|---|
| Source = `Mobile` (A2DP) | Volume du **sink A2DP** dans PipeWire/PulseAudio (volume absolu A2DP) | C'est ce que fait l'app Android ; pas de volume absolu SPP ; réponse immédiate. |
| Source = `D.IN`/HDMI/AUX | `VOLUME_UP/DOWN` SPP par pas de 1, avec `REQ_CUR_VOLUME` pour lire `courant/total` | Seules commandes démontrées ; permettre un `number` HA en approchant la cible par pas + relecture, sans supposer une commande absolue. |
| Mute | `MUTE` (toggle) + `REQ_CUR_MUTE` pour l'état | Toujours relire après toggle ; en A2DP, `setStreamMute` côté sink si disponible. |
| Volume micro / EQ / basses | Ne pas exposer en v1 | Non démontré sur K450. |

> Un `number.volume` HA pour D.IN peut être implémenté comme « cible » : lire le volume courant, envoyer N fois `VOLUME_UP`/`DOWN` (éventuellement espacées), puis relire pour confirmer. C'est approximatif et dépend de la réactivité de la barre ; à valider.

---

## 4. Options d'architecture comparées

### Option A — Runtime unifié sur un hôte Linux (cible recommandée)

Un seul service (ou un service principal + sous-processus) sur l'hôte :

- client Sendspin / moteur audio (inspiré de Sendspin BT Bridge ou l'utilisant comme bibliothèque) ;
- gestion BlueZ/A2DP via PipeWire/PulseAudio ;
- contrôleur SPP Samsung intégré ;
- orchestrateur et API HA (MQTT/HACS).

**Avantages** : transition Musique ↔ TV dans le même processus, moins de course entre services, une seule configuration, une seule source de vérité pour l'état, meilleure gestion des reconnexions.

**Inconvénients** : plus de code à écrire ou à contribuer au pont existant ; nécessite de comprendre son architecture interne (processus par lecteur, IPC JSON, etc.).

**Forme pragmatique** : ajouter au pont existant un **module de contrôle fournisseur** (Samsung SPP) qui :

- s'abonne aux événements de cycle de vie du lecteur (début/fin de flux, connexion A2DP) ;
- ouvre le SPP sur la même adresse ;
- expose des entités `select.source`, `button.power`, `number.volume`, `sensor.source`, et des actions HA ;
- sélectionne `Mobile` (6) avant le flux et `D.IN` (1) à l'arrêt si le mode TV est actif.

### Option B — Sendspin BT Bridge + démon SPP séparé (point de départ recommandé)

- **Sendspin BT Bridge** (dépôt `trudenboy/sendspin-bt-bridge`, état analysé au 18/12/2026) : gère BlueZ, A2DP, PulseAudio/PipeWire, la réception Sendspin, les reconnexions, l'interface web, l'intégration HA/MQTT.
- **Démon SPP Samsung** : petit service indépendant, API MQTT/REST, entités HA.
- **Automatisations HA** : orchestrent les deux (pause MA → D.IN ; Mobile → play MA).

**Avantages** : très peu de développement ; l'audio et la reconnexion Bluetooth sont déjà éprouvés ; le démon SPP est réutilisable si l'on migre vers A ; validation rapide du protocole sur la barre.

**Inconvénients** : deux services à déployer et à coordonner ; l'état « mode TV/Musique » vit dans HA (automatisations) plutôt que dans un seul processus ; risque de courses (le pont reconnecte A2DP pendant que le démon SPP croit être en D.IN) → prévoir des automatisations idempotentes et des re-sélections après reconnexion.

### Option B′ — Local Audio (Music Assistant) + démon SPP, sans Sendspin BT Bridge

L'application **Local Audio** de Music Assistant (`music-assistant/local-audio-addon`, documentée sur <https://www.music-assistant.io/player-support/local-audio/>) est un client **Sendspin** autonome : elle apparaît dans MA comme lecteur Sendspin et joue sur la sortie choisie dans son panneau Audio. En sélectionnant le *sink* A2DP de la barre (PipeWire/PulseAudio), elle assure la réception du flux MA **sans Sendspin BT Bridge**.

- **Avantages** : moins de dépendances tierces ; même protocole Sendspin que le reste de l'écosystème MA ; empreinte légère ; le démon SPP reste le seul code spécifique.
- **Inconvénients** : Local Audio est annoncée **expérimentale** ; elle ne gère ni l'appairage, ni la reconnexion A2DP, ni la veille/le réveil de la barre. Il faut des scripts/unités systemd ou BlueZ pour garantir que le sink A2DP existe et reste sélectionné, et pour re-sélectionner D.IN après reconnexion.
- **Verdict** : bon compromis si l'objectif est de **ne pas dépendre de Sendspin BT Bridge** tout en réutilisant un client Sendspin maintenu par Music Assistant. Sendspin BT Bridge reste plus robuste pour la gestion Bluetooth (plusieurs appareils, reconnexions, politiques de veille).

### Option C — Intégration directe dans Music Assistant (non recommandée)

Créer un *player provider* MA qui piloterait à la fois le SPP et la sortie A2DP de l'hôte.

**Pourquoi non** :

- MA est conçu pour tourner dans un conteneur/add-on sans accès privilégié au D-Bus BlueZ et au serveur audio de l'hôte ;
- il faudrait implémenter un transport audio propriétaire ou dépendre de Sendspin de toute façon ;
- le contrôle Samsung est spécifique et alourdirait le cœur de MA ;
- MA fournit précisément Sendspin pour les lecteurs externes ; l'écosystème existant (Sendspin BT Bridge) est le point d'extension naturel.

**Exception** : si MA tourne déjà sur un hôte Linux nu avec BlueZ/PipeWire accessibles, un plugin MA pourrait appeler un service SPP local. Mais cela reste plus couplé qu'un lecteur Sendspin externe.

### Option D — BlueALSA minimal (variante légère)

- Remplacer PipeWire/PulseAudio par BlueALSA pour exposer la barre en PCM ALSA.
- Avantages : pas de démon audio complet, empreinte réduite, adapté à un SBC très contraint.
- Inconvénients : pas de routage/mixage multi-applications, volume A2DP moins riche, Sendspin BT Bridge ne s'y branche pas directement ; il faudrait un client Sendspin capable de sortir sur ALSA.
- **Verdict** : intéressant seulement si l'hôte est très limité ou si l'on écrit un client Sendspin minimal ; sinon PipeWire/PulseAudio est plus simple.

### Option E — ESP32 classique

- **Faisable théoriquement** : ESP32 (BR/EDR) supporte A2DP *sink* et SPP ; on pourrait ouvrir SPP pour envoyer les mêmes trames et recevoir l'audio A2DP.
- **Difficultés** : il faut aussi un client Sendspin (WebSocket, codecs, horloge, buffering) ou un autre protocole MA, qui n'est pas une brique légère standard ; cohabitation Wi-Fi + BT + A2DP + SPP en RAM ; outillage de debug limité.
- **Verdict** : non recommandé en v1 ; à réévaluer si un client Sendspin ESP32 mature apparaît et si l'on veut un boîtier autonome sans Linux. Un ESP32-S3 (sans Bluetooth Classic) est exclu.

---

## 5. Comparaison synthétique

| Critère | A — Unifié Linux | B — Sendspin BT Bridge + SPP | B′ — Local Audio (MA) + SPP | C — Provider MA direct | D — BlueALSA | E — ESP32 classic |
|---|---|---|---|---|---|---|
| Réutilisation de l'existant | Élevée (Sendspin + BlueZ + PipeWire) | **Très élevée** (pont prêt + petit démon) | Élevée (client Sendspin MA + petit démon) | Faible | Moyenne | Faible |
| Effort de développement | Moyen | **Faible à moyen** | Faible à moyen (+ scripts BlueZ/audio) | Élevé | Moyen | Très élevé |
| Délai de validation | Moyen | **Court** | Court | Long | Moyen | Long |
| Contrôle des transitions TV ↔ Musique | **Très bon** | Bon (via HA) | Bon (via HA, plus de scripts) | Bon | Bon | Bon |
| Robustesse audio/Bluetooth | Bonne (à construire) | **Très bonne** (pont éprouvé) | Moyenne (Local Audio expérimental, reconnexions à gérer) | Dépend de MA | Moyenne | Faible/moyenne |
| Empreinte | Moyenne | Moyenne | **Faible à moyenne** | Moyenne | **Faible** | Très faible |
| Facilité de déploiement | Moyenne (D-Bus/audio) | Moyenne (deux services, même hôte) | Moyenne (Local Audio + audio/Bluetooth hôte) | Faible | Moyenne | Faible |
| Maintenabilité | Bonne | Bonne | Bonne | Faible (fork MA) | Moyenne | Difficile |
| Recommandation | **Cible** | **À faire d'abord pour la robustesse BT** | **À faire d'abord pour éviter le pont** | Non | Option si contrainte | Non (v1) |

---

## 6. Détails de déploiement

### 6.1 Accès BlueZ / audio depuis un conteneur ou un add-on

Quel que soit le mode (Docker, add-on HAOS, LXC), l'hôte du service doit pouvoir :

- parler à **BlueZ** sur le D-Bus système (`/run/dbus/system_bus_socket`) avec les permissions nécessaires pour gérer l'appairage et les profils ;
- accéder au serveur **PipeWire/PulseAudio** de l'utilisateur ou du système (socket dans `/run/user/<uid>/pulse`, `/run/user/<uid>/pipewire-0`, ou socket système) ;
- utiliser l'**adaptateur Bluetooth** (souvent via BlueZ, parfois accès direct au contrôleur pour `btmgmt`/Class of Device) ;
- être sur le **réseau de l'hôte** pour Sendspin (WebSocket vers MA) et MQTT.

En Docker, cela implique généralement `network_mode: host`, le montage du socket D-Bus, l'accès au socket audio et des capacités Bluetooth ; en add-on HAOS, vérifier que l'add-on a accès au D-Bus hôte et au matériel Bluetooth/audio (Sendspin BT Bridge est distribué comme add-on HA et règle ce point pour PulseAudio ; pour un démon séparé, reprendre la même politique d'accès). **C'est la partie la plus dépendante de l'installation** : à valider sur l'hôte cible avant d'écrire l'orchestrateur.

### 6.2 Appairage et découverte

1. `bluetoothctl` : `power on`, `agent on`, `default-agent`, `scan on`, repérer la barre (`[Samsung] Soundbar…` / `HW-K450…`), `pair`, `trust`, `connect`.
2. Vérifier le profil A2DP : `bluetoothctl info <MAC>` et coté PipeWire/PulseAudio la présence du sink (`pactl list sinks` / `wpctl status`).
3. Vérifier les services SDP de la barre (UUID SPP `00001101…`) et le canal RFCOMM. Si `sdptool` n'est pas disponible, tester les canaux 1 et 2 comme l'application.
4. Configurer l'agent d'appairage du pont (Sendspin BT Bridge en fournit un) pour que les reconnexions automatiques fonctionnent.

### 6.3 Exposition Home Assistant

Deux couches d'entités :

1. **Audio / MA** : le lecteur Sendspin apparaît comme `media_player.<barre>` via l'intégration officielle Music Assistant ; c'est lui qui porte Spotify, la lecture, le volume A2DP, les métadonnées.
2. **Contrôle Samsung** : entités propres (MQTT discovery ou intégration HACS) :
   - `select` source : `D.IN`, `Mobile (Bluetooth)`, `HDMI`, `AUX`, `USB` (selon modèle) ;
   - `switch` / `button` : alimentation (extinction), mute, BT power on/off ;
   - `number` volume : volume A2DP quand source Mobile, ou cible approchée par pas SPP en D.IN ;
   - `sensor` : source courante, volume courant/total, mute, modèle, état A2DP/SPP ;
   - `button` : « Revenir à la TV », « Mode musique », « Reconnecter ».

**Automatisations typiques** (sans orchestrateur A) :

- *Lancer Spotify sur la barre* :
  1. `select.source` → `Mobile` (ou appel du démon SPP) ;
  2. `media_player.play_media` sur le lecteur MA (Spotify) ou `media_player.media_play`.
- *Revenir à la TV* :
  1. `media_player.media_pause` (ou `media_stop`) ;
  2. `select.source` → `D.IN` ;
  3. éventuellement attendre 1–2 s puis relire la source.
- *Après reconnexion Bluetooth* : déclencher « source D.IN » si le mode TV est actif.

Avec l'orchestrateur A, ces séquences sont encapsulées dans un seul service et exposées comme des scripts/boutons uniques, ce qui évite les états incohérents.

### 6.4 Politique de lien et de veille (à tester)

| Politique | Avantages | Inconvénients |
|---|---|---|
| **Garder A2DP + SPP connectés** en mode TV (recommandé par défaut) | Bascule instantanée, évite les reconnexions et les bascules automatiques intempestives | Consommation de la barre, peut empêcher la veille ; occupation de l'adaptateur |
| Déconnecter A2DP après X minutes, garder SPP | Consommation réduite, SPP permet de réveiller/commander | La reconnexion A2DP peut forcer la source Bluetooth ; re-sélection D.IN nécessaire |
| Tout déconnecter après X minutes | Économie maximale | Réveil et reconnexion plus lents ; dépend du comportement de la barre |

Commencer par « tout connecté », mesurer la consommation/veille et la stabilité ; ajouter ensuite une politique de déconnexion si nécessaire.

### 6.5 Pourquoi pas un ESP32 en première version

Un ESP32 classique pourrait, en théorie, remplacer le Linux pour la partie Bluetooth (A2DP sink + SPP). Mais il faudrait y ajouter un client Sendspin complet et gérer la RAM/CPU du trio Wi-Fi + A2DP + SPP + décodage, avec un debug bien plus difficile. Le coût d'un Raspberry Pi Zero 2 W / Pi 4 ou d'un mini-PC d'occasion est faible au regard du temps de développement et de la fiabilité. L'ESP32 ne devient intéressant que si l'on veut un boîtier dédié sans OS, une fois un client Sendspin ESP32 disponible et stable.

---

## 7. Feuille de route proposée

### Phase 0 — Analyse statique (terminée)

- APK vérifiés, protocole et commandes documentés, faisabilité évaluée.

### Phase 1 — Validation SPP sur la barre (bench)

- Script Python minimal : connexion RFCOMM (UUID/canal 1–2), envoi `APP_START`, lecture `SYSTEM_INFO`, affichage `Product`/`ModelName`.
- Envoi de `REQUEST_SWITCH_SOURCE(1)` (D.IN) et vérification visuelle + réponse.
- Envoi de `REQUEST_SWITCH_SOURCE(6)` (Mobile), `HDMI`, `AUX`, `USB`.
- Requêtes volume/mute ; `VOLUME_UP/DOWN` et `MUTE` avec relecture.
- `REQUEST_CURRENT_BT_POWER_MODE`, `BLUETOOTH_POWER_ON/OFF` (prudence).
- Journaliser toutes les réponses non sollicitées.

### Phase 2 — Audio A2DP + coexistence

- Appairer via BlueZ, vérifier le sink A2DP dans PipeWire/PulseAudio, jouer un fichier test.
- Ouvrir le démon SPP en parallèle, vérifier que les commandes passent pendant la lecture.
- Tester D.IN pendant A2DP connecté, puis reconnexion A2DP et observation de la source.
- Décider de la politique de lien/veille.

### Phase 3 — Intégration Sendspin + HA

- Installer Sendspin BT Bridge (ou client Sendspin) sur le même hôte, vérifier l'apparition du lecteur dans MA/HA.
- Ajouter le démon SPP (MQTT/HACS) et les entités de contrôle.
- Écrire les scripts/automatisations « Musique » et « TV ».

### Phase 4 — Unification

- Regrouper orchestration et contrôle dans un service unique (extension du pont ou démon compagnon) ; un seul état, une seule API.
- Optionnel : contribute au projet Sendspin BT Bridge sous forme de module fournisseur Samsung, si le besoin est partagé.

---

## 8. Décision recommandée

1. **Court terme** : **Option B** (Sendspin BT Bridge + démon SPP + automatisations HA) pour la robustesse Bluetooth, ou **Option B′** (Local Audio de Music Assistant + démon SPP + scripts BlueZ/PipeWire) si l'on veut éviter une dépendance à Sendspin BT Bridge. Dans les deux cas, le démon SPP et les automatisations HA sont presque identiques ; seul le moteur qui possède A2DP/BlueZ change.
2. **Moyen terme** : **Option A** — un runtime unifié (processus unique ou orchestration étroite) pour rendre les transitions TV ↔ Musique déterministes et améliorer la robustesse.
3. **Ne pas** implémenter un provider MA dédié ni viser l'ESP32 en première version.
4. **Matériel** : un hôte Linux (Pi 4/5 ou mini-PC) avec un **dongle Bluetooth Classic dédié** ; pas de téléphone dans la boucle.
5. **Garde-fous** : ne pas exposer WOOFER/SOUND_MODE/EQ comme fonctions K450 avant validation ; ne pas utiliser de volume absolu SPP non démontré ; toujours re-interroger l'état après une commande sans acquittement ; prévoir la re-sélection de D.IN après toute reconnexion A2DP/ACL.

Cette approche satisfait l'objectif : **lancer Spotify depuis Home Assistant sans téléphone, puis revenir au son de la TV en une action**, tout en restant local, léger et fondé sur des briques existantes (BlueZ, PipeWire/PulseAudio, Sendspin, Music Assistant).
