# Résultats, références de code et conclusion de faisabilité

**Mission** : rétro-ingénierie statique de l'application Samsung Audio Remote (`com.samsung.samsungband`) pour la soundbar Samsung HW-K450 (2016), en vue d'une intégration locale Home Assistant.

**Nature des preuves** : tout ce qui suit provient de l'analyse statique des APK 1.3.7 et 1.5.16. **Aucune barre HW-K450 n'a été interrogée, aucune capture Bluetooth n'a été réalisée, aucun code d'intégration n'a été exécuté.** Les éléments « démontrés » le sont par lecture du code ; les éléments « inférés » ou « à vérifier » sont signalés comme tels.

**Livrables associés** : [`PROTOCOL.md`](PROTOCOL.md) (protocole détaillé), [`commands.json`](commands.json) (catalogue structuré des 151 entrées + 32 types de réponses), [`ARCHITECTURE.md`](ARCHITECTURE.md) (architectures et recommandation).

---

## 1. Conclusion en une page

| Question | Réponse | Niveau de certitude |
|---|---|---|
| Le protocole de commande est-il compris ? | Oui pour l'essentiel : SPP RFCOMM, UUID 1101, trames `FF GG LL OO DATA`, table de 150 commandes et 32 réponses. | **Élevé** (code) |
| Peut-on sélectionner D.IN directement ? | Oui : `REQUEST_SWITCH_SOURCE(1)` = `FF 0B 02 67 01`. | **Élevé** (code) ; à confirmer sur la barre |
| Peut-on sélectionner Bluetooth / A2DP ? | Oui : `REQUEST_SWITCH_SOURCE(6)` = `FF 0B 02 67 06` (« Mobile »). | **Élevé** (code) |
| Auth / chiffrement / mécanisme propriétaire ? | Aucun au niveau applicatif : RFCOMM insecure, aucune crypto, aucun challenge. Appairage Bluetooth standard uniquement. | **Élevé** (code) |
| Le canal de commande est-il indépendant de l'audio ? | Oui : SPP et A2DP sont deux profils distincts ouverts en parallèle par l'app. | **Élevé** (code) ; coexistence à valider |
| L'audio passe-t-il par un protocole propriétaire ? | Non : A2DP standard Android (`BluetoothA2dp`), aucun PCM sur SPP. | **Élevé** (code) |
| Peut-on tout faire depuis un seul Linux (contrôle + streaming) ? | Oui en principe : BlueZ + PipeWire/PulseAudio pour A2DP, socket RFCOMM pour SPP, client Sendspin pour Music Assistant. | **Faisabilité élevée**, à prototyper |
| Volume absolu ? | Non trouvé dans l'app ; seulement `+1/-1`, mute toggle et lecture du volume. | **Élevé** (absence dans le code) |
| Basses / modes sonores sur K450 ? | `WOOFER`, `SOUND_MODE`, `SURROUND_MODE`, `NIGHT_MODE` existent mais ne sont utilisés que par la télécommande SAT/GIGA ; support K450 non démontré. | **Faible** pour le support K450 |
| Même protocole sur d'autres Samsung ? | Oui pour la famille couverte par l'app (HW-J/K/M/N/R, GIGA) ; 1.5.16 ajoute des modèles et la source 64. | **Moyen-élevé** pour la table ; **faible** pour les fonctions effectivement supportées par chaque modèle |
| Architecture recommandée | Runtime Linux unique : A2DP + Sendspin via l'écosystème existant (Sendspin BT Bridge ou client Sendspin), complété par un petit démon SPP Samsung ; intégration HA/MQTT. | Voir `ARCHITECTURE.md` |

**Verdict** : l'objectif « piloter D.IN, lancer Spotify depuis Home Assistant sans téléphone, puis revenir à la TV » est **techniquement réaliste sans réimplémenter Bluetooth ni Spotify**. La partie contrôle repose sur un protocole simple et documenté ici ; la partie audio repose sur A2DP standard et sur Sendspin/Music Assistant. Le risque principal n'est pas le protocole mais l'**intégration opérationnelle** : coexistence A2DP/SPP sur la barre, comportement de réveil/bascule automatique, et validation des commandes non utilisées par l'UI soundbar (power, modes sonores).

---

## 2. Méthode et artefacts analysés

- APK 1.3.7 (20 980 600 o, SHA-256 `6efcde27…e0114`) et 1.5.16 (20 444 484 o, SHA-256 `3009f6a7…4032f`), signés Samsung (`CN=SRCNJ, OU=Samsung…`, certificat SHA-256 `c5875f02…f56c`).
- JADX 1.5.7, code et ressources ; `apksigner` pour la vérification de signature ; `aapt2` pour les manifestes.
- 1.3.7 : 1 dex, obfuscation forte, une bibliothèque native `libapm.so` (WebRTC SPL, non référencée par le Java).
- 1.5.16 : 1 dex, pas de natif, noms de classes lisibles (`TransferCommand`, `ResponseType`, `SocketOperator`, `BluetoothOperator`, `BluetoothAudioOperator`).

**Pourquoi 1.5.16 comme référence principale** : illisible en 1.3.7 à cause de l'obfuscation, il expose les mêmes concepts avec des noms parlants. La comparaison avec 1.3.7 confirme que les trames utiles à la HW-K450 sont identiques.

---

## 3. Ce que l'analyse statique démontre

### 3.1 Transport de commande : SPP/RFCOMM, pas BLE

- `a/b/c.java:22` : `UUID.fromString("00001101-0000-1000-8000-00805F9B34FB")`.
- `a/b/c.java:167` : `createInsecureRfcommSocketToServiceRecord(UUID)`.
- `a/b/c.java:176,185` : repli par réflexion sur `createInsecureRfcommSocket(1)` puis `(2)`.
- Aucune occurrence de `BluetoothGatt`, `BluetoothLeScanner` ou de profil GATT dans le code applicatif.
- L'écriture SPP est centralisée dans `controller/io/i.java:32` (`this.a.write(bArr)`) ; les octets viennent de la file alimentée par `SocketOperator.a(...)`.
- La lecture (`controller/io/h.java:58`) cherche `0xFF`, lit 3 octets d'en-tête, puis délègue au parseur `(GG, OO)`.

### 3.2 Format et commandes

- Format : `FF | GG | LL | OO | DATA…` (voir `PROTOCOL.md` § 4).
- `controller/b/e.java` contient **151 entrées d'énumération** (150 commandes utiles + `UNKNOWN_COMMAND`), avec pour chaque entrée un `a(Object...)` qui construit la trame.
- `commands.json` contient les 151 entrées avec trame, paramètres, réponse attendue, usage UI et niveau de pertinence K450.
- 32 types de réponses sont définis dans `a/b/d.java`, avec leurs parseurs.

### 3.3 Identification de la HW-K450

- La barre répond à `APP_START` par `SYSTEM_INFO_RESPONSE` avec `Product=1` et un `ModelName`.
- `InitApplication.v()` teste `Product == 1` ; `H()` retourne `false` pour un modèle `null`, `HW-J…` ou `HW-K…` ; `G()` retourne `true` pour la HW-K450 (seuls `J430/J370/J350/J250/K360/M360/N300/N360` sont exclus).
- Conséquence : la liste de sources de la soundbar (`controller/mylist/o.java:297-333`) est **D.in (1), AUX (19), Mobile (6), USB (3), HDMI (4)** pour la HW-K450. TV SoundConnect et Bluetooth (64) sont masqués pour `HW-K`.
- **D.IN est donc la source 1**, envoyée par `REQUEST_SWITCH_SOURCE`.

### 3.4 Lecture d'état

L'application n'a pas de heartbeat périodique général. Les états sont obtenus :

- au démarrage : `APP_START` → `SYSTEM_INFO` ;
- par requêtes explicites : `REQ_CUR_VOLUME`, `REQ_CUR_MUTE`, `REQ_CUR_REPEAT`, `REQ_NOW_PLAYING_TIME_*`, `REQUEST_CURRENT_BT_POWER_MODE`, `REQUEST_CURRENT_TRACK_INFO` ;
- par notifications non sollicitées ou réponses aux commandes : `SWITCH_SOURCE`, `CUR_PLAY_STATUS`, `PLAYBACK_STATUS`, `NOW_PLAYING_MODE`, `CUR_GET_CONNECTION_STATE` ;
- par callbacks Android pour A2DP et ACL (`CONNECTION_STATE_CHANGED`, `ACL_CONNECTED`, `ACL_DISCONNECTED`) et coupure du socket SPP.

---

## 4. De l'interface graphique aux octets : traçabilité

### 4.1 Sélection directe d'une source (D.IN, Mobile…)

1. L'utilisateur ouvre le sélecteur de source de `MusicFragment` ; `onItemClick` appelle `a(String)` (`controller/mylist/o.java:545-576`).
2. `a(str)` appelle `f(str)` (`o.java:442-482`) qui mappe :
   - `"D.in"` → `1`
   - `"Mobile"` → `6`
   - `"USB"` → `3`
   - `"HDMI"` → `4`
   - `"AUX"`/`"AUX1"` → `19`
3. `f.a(com.samsung.samsungband.controller.b.e.e, Integer.valueOf(id))` transmet la commande à `SendComandManager` (`controller/io/f.java`).
4. `SocketOperator.a(commande, args)` (`controller/io/g.java`) appelle `eVar.a(args)`, enfile le `byte[]`, et `SocketTransferTask` l'écrit sur le socket SPP.
5. `TransferCommand.REQUEST_SWITCH_SOURCE` (`controller/b/e.java:208-218`) construit `FF 0B 02 67 id`.
6. La réponse `FF 0B LL 67 id` est parsée par `ResponseType.SWITCH_SOURCE_COMMAND_RESPONSE` (`a/b/d.java:390-430`) et diffusée en broadcast interne `SWITCH_SOURCE_ACTION`, qui met à jour la source courante.

**Exemple D.IN** : `D.in` → `1` → `FF 0B 02 67 01`. C'est la commande à utiliser pour revenir à la TV.

### 4.2 Boutons de la télécommande

- Le layout associe chaque bouton à un ID de ressource Android (`R.id.btn_rm_power`, `R.id.btn_rm_source`, `R.id.btn_rm_mute`, `R.id.btn_rm_volume_up`, etc.).
- Au clic, `RemoteActivity` (`controller/b/a.java`) appelle `f.a(com.samsung.samsungband.a.b.a(viewId), new Object[0])`.
- `com.samsung.samsungband.a.b.a(int)` crée un événement contenant l'ID de vue ; `SendComandManager` le convertit en commande via `TransferCommand.a(int[])` → `TransferCommand.a(int)` : recherche de l'entrée dont le champ `bW` (ID de ressource) correspond (`controller/b/e.java:675-755`).
- Exemples : `btn_rm_power` → `POWER` (`FF 0B 02 20 01`), `btn_rm_source` → `SOURCE` (`FF 0B 03 67 90 00`), `btn_rm_mute` → `MUTE` (`FF 0B 02 74 00`), `btn_rm_volume_up` → `VOLUME_UP` (`FF 0B 03 7F 01 01`), `btn_rm_repeat` → `TOGGLE_REPEAT_MODE_REMOTE` (`FF 0B 03 19 00 00`).
- La télécommande SAT/GIGA (`controller/b/b.java`) utilise les mêmes mécanismes pour `WOOFER`, `SOUND_MODE`, `SURROUND_MODE`, `NIGHT_MODE` ; la télécommande soundbar (`controller/b/a.java`) ne les référence pas.

### 4.3 Volume et mute

- Boutons de la télécommande : `btn_rm_volume_up/down` → `VOLUME_UP`/`VOLUME_DOWN` (`FF 0B 03 7F 01 01` / `FF 0B 03 7F 01 00`).
- Touches volume physiques et popup volume (`controller/a.java`, `controller/MainActivity.java`, `controller/mylist/c.java`) : même logique, avec une différence importante :
  - si la source est `Mobile` **et** A2DP connecté (`InitApplication.b().c == true`), l'app applique `AudioManager.adjustStreamVolume(3, ±1, …)` ou `setStreamVolume(3, …)` ; le volume est transporté par A2DP ;
  - sinon (SPP seul ou autre source), elle envoie `VOLUME_UP`/`VOLUME_DOWN` par SPP.
- Le popup volume envoie `MUTE` (`controller/mylist/c.java:68`) ; en source `Mobile` sans SPP connecté, il utilise `AudioManager.setStreamMute(3, …)` à la place.
- La lecture de l'état est faite par `REQ_CUR_VOLUME` et `REQ_CUR_MUTE` ; les réponses `CUR_VOLUME_RESPONSE` / `CUR_MUTE_RESPONSE` mettent à jour le popup.

### 4.4 Alimentation

- `controller/b/a.java:571-593` : clic sur Power → boîte de dialogue « power off » ; sur confirmation, envoi de `com.samsung.samsungband.a.b.a(R.id.btn_rm_power)` → `POWER` (`FF 0B 02 20 01`).
- `controller/BTConnectInitActivity.java:157` : bouton « Skip » → même commande.
- `controller/SettingActivity.java:288-299` : interrupteur « BT power on » → `BLUETOOTH_POWER_ON`/`_OFF` ; état lu par `REQUEST_CURRENT_BT_POWER_MODE`.
- `CUR_GET_CONNECTION_STATE` (`FF 08 LL 01 00`) : la réception d'un payload `00` émet `SET_POWER_OFF` et nettoie la session.

### 4.5 Lecture de musique depuis le téléphone

- `LocalAudio` (`a/d/f.java`) utilise `MediaPlayer` avec un fichier local ; `AudioPlayingManager` gère lecture/pause/stop et les notifications.
- `g.java` (`RemotePlayer`) envoie `PLAY_SELECTED_SONG` (`FF 0D 03 02 adresse[2]`) et `STOP` (`FF 0B 02 03 01`) pour les morceaux stockés sur USB/CD (lecture distante).
- Pour `Mobile`, le son est lu localement sur le téléphone et sort par A2DP ; aucun échantillon audio n'est envoyé par SPP.

---

## 5. Diffusion audio : réponse détaillée

### 5.1 Profil utilisé

**A2DP standard**, via le profil Android `BluetoothA2dp`. L'application :

- demande la connexion du profil A2DP par réflexion (`BluetoothA2dp.connect(device)`) ;
- surveille `CONNECTION_STATE_CHANGED` ;
- lit l'audio avec `MediaPlayer` (ou laisse une app tierce comme Spotify utiliser la route A2DP) ;
- règle le volume sur `STREAM_MUSIC` Android.

Aucun codec, transport ou chiffrement audio propriétaire n'est implémenté dans l'APK. Aucun `AudioTrack` alimenté par un flux n'est présent. `RecordDataService` (AudioRecord 8 kHz) est déclaré mais non démarré dans le code analysé ; `libapm.so` (WebRTC SPL) n'est référencé par aucun code Java.

### 5.2 Connexion, réveil, lecture, pause, volume, déconnexion

| Aspect | Implémentation observée |
|---|---|
| Connexion audio | `BluetoothA2dp.connect` par réflexion, après sélection de la source `Mobile` (6) ; en cas d'échec, retry après 5 s puis toutes les 3 s (`controller/io/b.java`) |
| Réveil | Non piloté par une commande SPP dédiée ; la connexion ACL/A2DP d'un appareil appairé peut réveiller la barre (comportement Samsung documenté) |
| Lecture / pause | `MediaPlayer.start()/pause()` pour l'audio local du téléphone ; pour Spotify ou une app tierce, AVRCP/MediaSession Android gère le transport |
| Volume | `AudioManager` flux 3 (MUSIC), volume maximal forcé après connexion A2DP ; boutons matériels et popup utilisent `setStreamVolume`/`adjustStreamVolume` |
| Déconnexion | `BluetoothA2dp.disconnect` par réflexion à la sortie de l'app ou au nettoyage ; côté SPP, fermeture du socket à la perte ACL ou à la sortie |

Le volume de la barre en A2DP est donc réglé par le **volume absolu A2DP** (côté téléphone/Linux), pas par les commandes SPP. Les commandes SPP `VOLUME_UP/DOWN` ne servent que lorsque l'app n'a pas la main sur A2DP.

### 5.3 Canaux indépendants et usage simultané

- **Dans l'application** : SPP et A2DP sont ouverts en même temps ; le changement de source ne ferme pas A2DP ; les commandes SPP restent disponibles pendant la lecture.
- **Depuis un même Linux** : un même adaptateur Bluetooth et une même connexion ACL peuvent porter simultanément le profil A2DP (PipeWire/PulseAudio/BlueALSA via BlueZ) et un socket RFCOMM SPP (UUID 1101 ou canal 1/2). C'est exactement ce que fait l'app Android. Il n'y a donc pas de conflit de principe.
- **Points à vérifier sur la barre** :
  1. la barre accepte-t-elle une connexion SPP alors que A2DP est déjà établi (et inversement) ?
  2. la sélection de D.IN via SPP garde-t-elle le lien A2DP connecté sans forcer le retour en Bluetooth ?
  3. la reconnexion A2DP (ou ACL) force-t-elle la source en Bluetooth, et à quel moment ?
  4. le lien SPP permanent maintient-il la barre éveillée ou empêche-t-il la veille ?

### 5.4 BlueZ + PipeWire ou BlueALSA

**Recommandation : BlueZ + PipeWire (ou PulseAudio, selon l'environnement) + client Sendspin.** Cette combinaison réutilise :

- BlueZ pour l'appairage, la découverte, l'ACL, A2DP (source) et le socket RFCOMM ;
- PipeWire/PulseAudio (avec WirePlumber) pour exposer la barre comme *sink* A2DP et router l'audio des applications ;
- un client Sendspin (ou Sendspin BT Bridge) pour recevoir le flux de Music Assistant et le jouer sur ce sink.

BlueALSA est une alternative **plus légère** (pas de serveur de son complet) : elle expose des PCM ALSA et peut suffire sur un Linux minimal ou un SBC. Elle est moins pratique pour :

- le routage/mixage et le contrôle de volume par application ;
- l'intégration avec Sendspin BT Bridge, qui s'appuie sur PulseAudio/PipeWire ;
- l'exposition d'un lecteur HA via Music Assistant (il faudrait un client Sendspin capable de sortir sur ALSA).

Pour un premier prototype, **PipeWire/PulseAudio est le chemin le plus court** ; BlueALSA reste une option d'optimisation si l'empreinte mémoire/CPU compte.

### 5.5 Recevoir un flux de Music Assistant et apparaître comme lecteur HA

- Music Assistant (MA) expose nativement le **fournisseur Sendspin**. Un client Sendspin sur le Linux s'y connecte, reçoit l'audio (PCM/FLAC/Opus selon la qualité choisie) et le joue sur le sink A2DP de la barre.
- MA expose chaque lecteur Sendspin comme `media_player` dans Home Assistant via l'intégration officielle Music Assistant. Aucun développement Spotify n'est nécessaire : Spotify reste une source MA, lancée depuis HA/MA.
- Les commandes Samsung SPP (source, power, mute, volume, état) sont hors du protocole Sendspin. Il faut les exposer séparément : entités MQTT/HA ou petite intégration HACS (par exemple `select.source`, `switch.power`, `number.volume`, `sensor.source`), ou les greffer au pont existant.
- Sendspin BT Bridge expose déjà les haut-parleurs Bluetooth comme lecteurs MA et fournit une intégration HA (MQTT/HACS) pour les aspects Bluetooth (RSSI, batterie, reconnexion, etc.). Il **ne fait pas de SPP** (recherche dans le dépôt au 18/12/2026 : aucune référence à RFCOMM/SPP/00001101) : le volet Samsung doit être ajouté.
- **Variante sans Sendspin BT Bridge** : l'application **Local Audio** de Music Assistant (`music-assistant/local-audio-addon`, annoncée expérimentale) est elle-même un client Sendspin qui joue sur la sortie choisie dans son panneau Audio. En sélectionnant le *sink* A2DP de la barre, elle reçoit le flux MA sans passer par un pont tiers. Il faut alors gérer soi-même BlueZ/PipeWire (appairage, reconnexion A2DP, sink par défaut) et le démon SPP. C'est la voie la plus directe pour « ne pas dépendre de Sendspin BT Bridge », au prix de moins d'automatismes de reconnexion Bluetooth.

### 5.6 Intégration directe à Music Assistant ou Sendspin BT Bridge + contrôle séparé ?

**À court terme** : réutiliser Sendspin BT Bridge **ou** l'application Local Audio de Music Assistant (client Sendspin) **et** ajouter un service de contrôle SPP séparé. Sendspin BT Bridge apporte en plus la gestion des reconnexions/veilles Bluetooth ; Local Audio réduit la dépendance à un projet tiers mais laisse BlueZ/PipeWire à administrer. Dans les deux cas, c'est le chemin qui demande le moins de code nouveau et qui valide rapidement le protocole sur la barre.

**À moyen terme** : regrouper le tout dans un **runtime unifié** sur le même hôte Linux :

- soit un service « bridge » unique qui embarque le client Sendspin et le démon SPP Samsung (par exemple une extension de Sendspin BT Bridge ou un démon compagnon) ;
- soit deux processus sur le même hôte, partageant le même adaptateur et la même base BlueZ, avec une petite API/état communs.

**Pourquoi pas une intégration directe dans Music Assistant** :

- MA est un serveur multimédia portable (souvent dans l'add-on HA) ; lui donner accès au D-Bus BlueZ et au serveur audio de l'hôte est plus intrusif et moins portable qu'un client externe ;
- Sendspin est le mécanisme d'extension prévu pour les lecteurs externes ; réutiliser ce protocole évite de recréer un transport audio et le moteur de lecture ;
- le contrôle Samsung est spécifique et n'a pas sa place dans le cœur de MA ; une couche d'intégration HA/MQTT ou un plugin de pont est plus maintenable.

**Comparaison détaillée** : voir `ARCHITECTURE.md` § 4.

### 5.7 ESP32 classique ?

**Techniquement envisageable, mais non recommandé pour une première version :**

- Un ESP32 classique (BR/EDR) sait faire A2DP *sink* et SPP dans ESP-IDF ; les deux profils peuvent cohabiter sur le même contrôleur. Un ESP32-S2/S3/C3 (BLE seulement) est exclu.
- Il faudrait en plus implémenter un client Sendspin (WebSocket, négociation, réception PCM/FLAC/Opus, horloge) ou un autre protocole MA, ce qui n'existe pas comme brique légère prête à l'emploi ; le buffering/jitter et la synchronisation sont non triviaux.
- La pile Bluetooth Classic ESP32 a une RAM limitée (A2DP + SPP + Wi-Fi + client Sendspin simultanément), et le débogage est plus difficile.
- Un Raspberry Pi / mini-PC Linux réutilise BlueZ, PipeWire, Sendspin BT Bridge et les outils de diagnostic sans développement bas niveau.

L'ESP32 pourrait devenir intéressant plus tard comme **boîtier dédié minimal** si un client Sendspin ESP32 mature existe et si le besoin est un appareil autonome sans Linux. Pour l'objectif « Spotify depuis HA puis retour TV », le Linux est plus simple et plus fiable.

---

## 6. Faisabilité : réponses synthétiques

### 6.1 Protocole suffisamment compris ?

Oui pour le **contrôle** : transport, format, commandes clés, mapping des sources, parseurs de réponses et séquences d'initialisation sont documentés. Les incertitudes portent sur le **comportement de la barre** (réponses exactes, commandes GIGA, power), pas sur la structure du protocole.

### 6.2 Mécanismes propriétaires, auth, chiffrement ?

- Aucun chiffrement ni signature applicative dans les trames analysées.
- Aucun mot de passe/ PIN applicatif : appairage Bluetooth classique standard.
- SPP ouvert en **insecure** ; le lien ACL peut être chiffré par Bluetooth si l'appairage le négocie, mais l'application ne le vérifie ni ne l'exploite.
- Seule « protection » : la barre doit être appairée, et le canal RFCOMM doit être le bon (UUID 1101 ou canaux 1/2).

### 6.3 Canal de commande indépendant de la source audio ?

Oui au niveau Bluetooth : SPP et A2DP sont séparés. Le code ouvre SPP en continu et A2DP seulement pour `Mobile`. Une bascule D.IN ou une commande de transport peut être envoyée sans flux audio actif. La seule réserve est le comportement de la barre (bascule automatique, mise en veille, etc.).

### 6.4 Sélection directe de D.IN possible ?

Oui : `REQUEST_SWITCH_SOURCE(1)`, trame `FF 0B 02 67 01`, documentée par Samsung et implémentée dans l'application. C'est le point le plus sûr du protocole. La réponse attendue est `SWITCH_SOURCE_COMMAND_RESPONSE` avec `sourceType=1`.

### 6.5 Solution unifiée contrôle + streaming ?

Oui : un seul Linux avec un adaptateur Bluetooth classique, BlueZ + PipeWire/PulseAudio, un client Sendspin (ou Sendspin BT Bridge) et un démon SPP Samsung. Aucun téléphone n'est requis ; Spotify reste piloté par Music Assistant/HA.

### 6.6 Architecture la plus simple, fiable et légère ?

- **Matériel** : mini-PC x86 ou Raspberry Pi 4/5 ; adaptateur Bluetooth USB classique dédié à la barre ; pas d'ESP32 en v1.
- **Logiciel** : BlueZ + PipeWire (ou PulseAudio) ; Sendspin BT Bridge ou client Sendspin ; démon SPP Samsung (Python `socket(AF_BLUETOOTH, SOCK_STREAM, BTPROTO_RFCOMM)` ou D-Bus `Profile1`) ; exposition HA via MQTT ou intégration HACS ; automatisations HA pour `Spotify → source Mobile → D.IN`.
- **Fiabilité** : privilégier un adaptateur dédié, éviter le partage Wi-Fi/BT, prévoir reconnexion et re-sélection de source, journaliser les réponses.

### 6.7 Autres modèles Samsung ?

La table de commandes est partagée par l'application avec les GIGA et les soundbars **HW-J / HW-K / HW-M / HW-N / HW-R** (et `HW-Q6*R` selon la description Play Store). 1.5.16 ajoute des règles de modèles plus récents. Les commandes de base (sources, power, volume, transport) sont probablement communes à la famille, mais :

- les sources disponibles et les fonctions exposées varient ;
- `WOOFER`, `SOUND_MODE`, etc. sont dans une télécommande SAT/GIGA et pas dans l'UI soundbar ;
- les modèles plus récents peuvent utiliser des variantes (source 64, etc.) non testées ici.

Une intégration générique devra donc être pilotée par un profil de capacités (modèle / `SYSTEM_INFO`) plutôt que d'exposer toutes les commandes à tous les appareils.

---

## 7. Solution unifiée vs Sendspin BT Bridge + contrôle séparé

| Critère | Unifié (un service : Sendspin + SPP + audio) | Sendspin BT Bridge + démon SPP séparé | Local Audio (MA) + démon SPP, sans pont | Intégration directe MA |
|---|---|---|---|---|
| Réutilisation | Élevée si bâti sur client Sendspin + BlueZ/PipeWire | **Très élevée** : le pont existant gère A2DP, reconnexions, HA | Élevée : client Sendspin fourni par MA ; BlueZ/PipeWire à administrer | Faible : tout est à réécrire dans MA |
| Effort initial | Moyen | **Faible** : démon SPP + quelques entités | Faible à moyen : démon SPP + scripts BlueZ/PipeWire | Élevé |
| Complexité de déploiement | Un conteneur/service | Deux services sur le même hôte, même adaptateur | Local Audio + démon SPP + configuration audio/Bluetooth de l'hôte | MA doit accéder au Bluetooth/audio de l'hôte |
| Contrôle fin des transitions | **Meilleur** : le même processus connaît lecture et source | Bon avec API/automatisations, mais coordination à écrire | Bon avec automatisations ; dépend des scripts de reconnexion | Bon mais couplage fort |
| Robustesse | À construire | **Éprouvée** pour l'audio/Bluetooth par le pont | Moyenne : Local Audio est expérimental et ne gère pas les reconnexions Bluetooth | Dépend de MA |
| Poids | Léger à moyen (Python/Linux) | Léger (pont existant + démon) | Léger (Local Audio + démon) | Moyen |
| Évolution | Bonne si le pont devient un composant du projet | Bonne : démon SPP réutilisable | Bonne : démon SPP réutilisable | Mauvaise : fork MA |
| Recommandation | **Cible à moyen terme** | **Point de départ recommandé si l'on veut la robustesse BT** | **Point de départ si l'on veut éviter le pont** | À éviter |

Détails et schémas dans [`ARCHITECTURE.md`](ARCHITECTURE.md).

---

## 8. Incertitudes et risques classés

### 8.1 Risques fonctionnels à valider sur la barre

1. **Sélection D.IN** : trame certaine ; vérifier que la barre répond et bascule effectivement, notamment quand A2DP est connecté.
2. **Bascule automatique en Bluetooth** : la barre peut revenir sur `Mobile` à la reconnexion A2DP/ACL ; prévoir une re-sélection D.IN après connexion ou garder A2DP connecté à vide.
3. **Power** : `POWER` (`FF 0B 02 20 01`) est utilisée comme « off » avec confirmation ; vérifier si c'est un standby, un toggle ou une extinction, et comment rallumer (A2DP/ACL, bouton).
4. **Réveil** : aucune commande d'allumage dans l'app ; le réveil par reconnexion d'un appareil appairé est documenté Samsung mais non analysé.
5. **Volume** : pas de volume absolu SPP. En A2DP, utiliser le volume absolu A2DP (PipeWire/PulseAudio) ; en D.IN, seules les commandes relatives sont démontrées. Le niveau D.IN ne peut donc être ajusté que par pas de ±1 (ou par la télécommande physique) tant qu'une commande absolue n'est pas découverte.
6. **Mute** : trame certaine, sémantique toggle inférée ; toujours relire `REQ_CUR_MUTE`.
7. **Modes son / basses** : ne pas exposer `WOOFER`, `SOUND_MODE`, `SURROUND_MODE`, `NIGHT_MODE` comme « supportés K450 » avant test ; ils sont dans la télécommande SAT/GIGA.
8. **SPP canal** : l'UUID 1101 devrait permettre de trouver le canal par SDP ; sinon tester 1 puis 2 comme l'app.
9. **Durée de vie du lien SPP** : un SPP permanent peut empêcher la veille ou consommer ; prévoir une politique de déconnexion ou tester la veille.

### 8.2 Risques d'implémentation Linux

- **Accès BlueZ/D-Bus et audio** depuis un conteneur : monter le socket D-Bus système, utiliser le réseau hôte, donner accès au serveur PipeWire/PulseAudio et à l'adaptateur (souvent `--privileged` ou capabilities `NET_ADMIN`/`NET_RAW` + D-Bus). C'est le point d'infrastructure le plus délicat.
- **Un adaptateur par barre** : pour une seule soundbar, un adaptateur dédié suffit ; pour plusieurs, un adaptateur par 2–3 appareils est recommandé par Sendspin BT Bridge.
- **Coexistence Wi-Fi/BT** : sur Raspberry Pi, préférer un adaptateur USB ou configurer correctement l'antenne ; éviter les coupures.
- **Réconciliation d'état** : les réponses SPP ne sont pas corrélées par identifiant de requête ; certaines commandes n'ont pas de réponse. Le démon doit parser le flux en continu et re-interroger après des délais, sans supposer un acquittement pour chaque commande.
- **SPP et Audio sur le même hôte** : ouvrir SPP après appairage, avant ou après A2DP ; ne pas fermer le socket en cas de changement de source ; gérer les erreurs `EPIPE`/`ECONNRESET` et la reconnexion ACL.

### 8.3 Zones d'ombre du protocole

- `ACK` et `REQUEST_TITLE` (XOR) : builders présents, aucun appel UI ; sémantique non validée.
- `GET_CURRENT_SOURCE` : présente mais non appelée.
- `APP_END` : non appelée.
- `SOURCE` (source suivante) : mapping certain, mais l'ordre de cycle des sources dépend du firmware.
- `CUR_GET_CONNECTION_STATE` : le parseur attend `00` ; le lien exact avec `POWER` ou une extinction automatique n'est pas démontré.
- Certaines réponses (`AUDIO_EFFECT`, `TONE_EQ_VALUE`, `TVSC_INFO`) ne concernent pas la K450 ou ne sont pas exposées par l'UI soundbar.

---

## 9. Plan de validation recommandé (hors périmètre actuel)

Quand la barre sera accessible :

1. **Appairage et SDP** : appairer avec `bluetoothctl`, lister les services SDP, identifier le canal RFCOMM du service `00001101…`.
2. **SPP seul** : ouvrir un socket RFCOMM, envoyer `APP_START` (`FF 08 02 01 01`), journaliser la réponse `SYSTEM_INFO` (Product, ModelName) ; vérifier `ModelName` contient `HW-K`.
3. **D.IN** : envoyer `FF 0B 02 67 01`, journaliser la réponse et vérifier la bascule optique ; répéter avec `Mobile` (`…06`), `HDMI` (`…04`), `AUX` (`…13`), `USB` (`…03`).
4. **Volume/mute** : `REQ_CUR_VOLUME` (`FF 0B 02 7F 00`), `REQ_CUR_MUTE` (`FF 0B 03 74 10 00`), puis `VOLUME_UP/DOWN` et `MUTE`, en relisant après chaque commande.
5. **A2DP concurrent** : connecter A2DP via BlueZ/PipeWire, vérifier que SPP reste opérationnel ; envoyer D.IN pendant A2DP ; vérifier que la barre reste sur D.IN ou bascule.
6. **Bascule automatique** : déconnecter/reconnecter A2DP, observer si la source revient sur Mobile ; mesurer le délai.
7. **Power** : tester `POWER` avec un moyen de rallumage ; vérifier la trame d'extinction reçue et le comportement de reconnexion.
8. **BT power** : `BLUETOOTH_POWER_ON/OFF` et `REQUEST_CURRENT_BT_POWER_MODE` ; vérifier l'effet sur la reconnexion et le réveil.
9. **Modes son** : tester `WOOFER`, `SOUND_MODE`, `SURROUND_MODE`, `NIGHT_MODE` uniquement en dernier, avec mesure de l'effet (ou absence d'effet) ; ne pas les exposer par défaut.
10. **Recherche d'un volume absolu** (optionnel) : tester avec prudence `FF 0B 02 7F xx` sur plusieurs valeurs et vérifier la réponse ; ne l'intégrer que si confirmé.

---

## 10. Conclusion

L'analyse statique répond aux deux objectifs principaux :

- **Piloter la barre** : le protocole SPP est simple, non chiffré, et la sélection directe de D.IN (`FF 0B 02 67 01`) comme de Bluetooth/A2DP (`FF 0B 02 67 06`) est démontrée par le code. Power, volume relatif, mute et transport sont également documentés.
- **Diffuser de l'audio depuis Linux** : l'application n'utilise aucun protocole audio propriétaire ; c'est A2DP standard. Un hôte Linux peut donc réutiliser BlueZ + PipeWire/PulseAudio pour A2DP et un client Sendspin pour recevoir Spotify de Music Assistant, sans réimplémenter Spotify ni Bluetooth.

La solution la plus simple et la plus fiable à court terme est : **Sendspin BT Bridge (ou client Sendspin équivalent) pour l'audio + un petit démon SPP Samsung pour le contrôle + une exposition HA/MQTT**. À moyen terme, ces deux briques peuvent être réunies dans un même service pour une expérience unifiée. L'ESP32 classique n'est pas recommandé pour une première version.

Les seuls points bloquants potentiels seraient matériels/comportementaux (coexistence A2DP/SPP sur la barre, réveil, power, volume absolu en D.IN), et non l'absence de compréhension du protocole.
