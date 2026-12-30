# Protocole Samsung Audio Remote / Soundbar HW-K450

**Objet** : documentation du protocole de commande Bluetooth identifié par analyse statique des APK `com.samsung.samsungband` 1.3.7 et 1.5.16.

**Périmètre** : aucun accès à la barre HW-K450, aucune capture Bluetooth, aucun test d'émission. Les octets et les parseurs sont lus dans le code décompilé ; le comportement matériel réel reste à confirmer (voir § 10).

**Sources principales** (arborescence JADX 1.5.7, version 1.5.16 moins obfusquée) :

- `jadx/v1516/sources/com/samsung/samsungband/controller/b/e.java` : table des 151 commandes (`TransferCommand`).
- `jadx/v1516/sources/com/samsung/samsungband/controller/io/h.java` et `i.java` : réception et émission SPP.
- `jadx/v1516/sources/com/samsung/samsungband/a/b/c.java` : ouverture du socket RFCOMM.
- `jadx/v1516/sources/com/samsung/samsungband/a/b/d.java` : types et parseurs de réponses.
- `jadx/v1516/sources/com/samsung/samsungband/controller/io/b.java` : A2DP (`BluetoothAudioOperator`).
- `jadx/v1516/sources/com/samsung/samsungband/controller/mylist/o.java` : sélection de source côté sonbar.
- `jadx/v1516/sources/com/samsung/samsungband/controller/InitApplication.java` : détection soundbar/modèle, états.
- `jadx/v1516/sources/com/samsung/samsungband/controller/b/a.java` et `b.java` : télécommandes soundbar et SAT/GIGA.
- `jadx/v1516/sources/com/samsung/samsungband/controller/SettingActivity.java` : alimentation Bluetooth.

Le catalogue complet, structuré pour outillage, est dans [`commands.json`](commands.json).

---

## 1. Résumé exécutif

1. Le contrôle passe par **Bluetooth Classic RFCOMM/SPP** (UUID standard `00001101-0000-1000-8000-00805f9b34fb`), avec repli sur les canaux RFCOMM 1 puis 2. **Aucun BLE/GATT** n'est utilisé.
2. Le protocole est une trame binaire simple : `FF | groupe | longueur | opcode | paramètres`. Pas de TLS, pas de challenge, pas de chiffrement applicatif, pas de CRC général.
3. La sélection directe de source est la commande `REQUEST_SWITCH_SOURCE` :
   - **D.IN : `FF 0B 02 67 01`**
   - **Mobile / Bluetooth A2DP : `FF 0B 02 67 06`**
   - HDMI : `FF 0B 02 67 04`
   - AUX : `FF 0B 02 67 13` (19)
   - USB : `FF 0B 02 67 03`
4. L'application ouvre **SPP et A2DP en parallèle** vers la même adresse. Le canal SPP sert aux commandes ; l'audio passe par **A2DP standard Android**, pas par le SPP.
5. Aucune commande de **réglage absolu du volume** n'existe dans l'application : seulement `+1`, `-1`, mute (toggle) et lecture du volume (courant/total). Aucune commande de **niveau de basses** n'est exposée pour la soundbar.
6. La table des commandes est **identique** entre 1.3.7 et 1.5.16 pour les 150 commandes utiles ; 1.5.16 ajoute surtout la source 64 « Bluetooth » et la gestion de modèles plus récents.
7. La HW-K450 est traitée comme une **soundbar** (`Product=1`) de la famille **HW-K** : cela masque certaines sources (TV SoundConnect) mais **D.IN reste la source 1** et HDMI est proposé.

---

## 2. Objets analysés et vérification

| APK | Taille | SHA-256 | SHA-1 (signataire) | Version |
|---|---:|---|---|---|
| `audio-remote-1.3.7.apk` | 20 980 600 o | `6efcde278f762eedb8bd8add544ced6b0f599de42b50f5427ef53fc40a3e0114` | `2E:D0:7F:2B:BE:AC:69:F4:B3:99:90:85:59:BB:9E:8B:04:FB:0F:88` | 1.3.7 (7), minSdk 11, target 19 |
| `audio-remote-1.5.16.apk` | 20 444 484 o | `3009f6a78a7e0faf2d622761a5ab2c7309f99aa5397ae1af825511999584032f` | `2E:D0:7F:2B:BE:AC:69:F4:B3:99:90:85:59:BB:9E:8B:04:FB:0F:88` | 1.5.16 (1516), minSdk 14, target 26 |

- Signature vérifiée avec `apksigner` : `CN=SRCNJ, OU=Samsung, O=Samsung, L=Nanjing, ST=Jiangsu, C=CN`, empreinte SHA-256 `c5875f022f8f60f2b445907176f54f46fba9f1e67e7f6af31683da1815b9f56c`. Les deux APK sont signés par le même certificat Samsung.
- Téléchargement effectué depuis les miroirs APKPure des APK APKMirror (pages 1.3.7 et 1.5.16), l'accès direct à APKMirror étant protégé par Cloudflare.
- Décompilation : JADX 1.5.7 (code + ressources). Quelques erreurs de décompilation JADX sur des classes internes n'affectent pas les classes protocole analysées ici.
- 1.3.7 contient une bibliothèque native `lib/armeabi/libapm.so` (WebRTC SPL, 103 788 o, symboles `WebRtcSpl_*`), absente en 1.5.16. Aucun appel `System.loadLibrary`/`native` n'a été trouvé dans le code Java ; aucun lien avec le protocole SPP n'a été identifié. 1.5.16 ne contient aucune bibliothèque native.

---

## 3. Transport Bluetooth

### 3.1 SPP / RFCOMM (canal de commande)

Dans `a/b/c.java` (équivalent `a/b/b.java` + `a/b/c.java` en 1.3.7) :

- UUID : `00001101-0000-1000-8000-00805F9B34FB` (SPP standard), constante `a`.
- Étape nominale : `BluetoothDevice.createInsecureRfcommSocketToServiceRecord(UUID)`.
- En cas d'échec : réflexion `createInsecureRfcommSocket(1)`, puis `createInsecureRfcommSocket(2)`.
- Le socket est **insecure** (pas d'authentification MITM demandée au niveau RFCOMM). L'appairage classique Android (`createBond`, `removeBond`) est géré séparément.
- Une fois connecté : `new g(socket.getInputStream(), socket.getOutputStream(), handler)` démarre :
  - `SocketTransferTask` (`controller/io/i.java`) : prend les trames dans une `BlockingQueue` (poll 3 s) et appelle `OutputStream.write(byte[])`. **Aucun autre flux n'est écrit sur le SPP** : l'audio n'y passe pas.
  - `SocketReceiveTask` (`controller/io/h.java`) : lit l'entrée.
- Un délai de 1 s est observé à la construction de `SocketOperator` avant de considérer les tâches prêtes.

### 3.2 A2DP (canal audio)

L'application n'implémente ni codec ni transport audio propriétaire :

- `controller/io/b.java` (`BluetoothAudioOperator`) se connecte au profil Android `BluetoothProfile.A2DP` (profil 2) via `getProfileProxy`.
- Elle appelle `BluetoothA2dp.connect(BluetoothDevice)` / `disconnect(...)` par réflexion sur les méthodes cachées (`getDeclaredMethod("connect", BluetoothDevice.class)`).
- Elle écoute `android.bluetooth.a2dp.profile.action.CONNECTION_STATE_CHANGED` (`STATE_CONNECTED=2`, `STATE_CONNECTING=1`, `STATE_DISCONNECTED=0`).
- La lecture locale du téléphone (`a/d/f.java`, `LocalAudio`) utilise `android.media.MediaPlayer` ; le son sort par la route audio Android, donc par A2DP quand le profil est connecté.
- Le volume est alors réglé sur le flux Android `STREAM_MUSIC` (3) via `AudioManager.setStreamVolume` / `setStreamMute` ; l'application met ce flux au maximum après connexion A2DP (`InitApplication.a(streamMaxVolume, "BluetoothAudioOperator")`).

### 3.3 Cycle de connexion observé dans le code

1. L'utilisateur choisit un appareil appairé ; l'app lance `BluetoothOperator.a(device)` qui ouvre le SPP (UUID 1101, puis canaux 1/2).
2. Après connexion SPP, `MainActivity` envoie `APP_START` si les informations système ne sont pas encore connues.
3. La barre répond avec `SYSTEM_INFO` (`Product=1`, `ModelName`), ce qui identifie la soundbar et déclenche la construction de l'interface.
4. Pour passer en audio Bluetooth, l'app sélectionne la source `Mobile` (6) puis, si nécessaire, déclenche la connexion A2DP (`BluetoothAudioOperator.b()`). À l'inverse, la réception de l'état A2DP `CONNECTED` provoque un broadcast interne `SWITCH_SOURCE_ACTION` avec `sourceType=6`, une mise à jour de l'UI et le passage du volume média Android au maximum.
5. Quand l'utilisateur quitte l'application ou choisit une autre source, l'app arrête `MediaPlayer` mais **ne déconnecte pas systématiquement A2DP** : `BluetoothAudioOperator.c()` (déconnexion A2DP) n'est appelé qu'à la sortie de l'application / au kill du service de notification. Une bascule vers D.IN peut donc se faire avec un lien A2DP encore établi (hypothèse forte, à confirmer sur la barre).

### 3.4 Discovery et appairage

- Découverte Bluetooth classique (`ACTION_FOUND`, `ACTION_DISCOVERY_STARTED/FINISHED`), appairage `createBond` par réflexion, désappairage `removeBond`.
- Les périphériques sont filtrés par nom (`[Samsung] Soundbar…`, `[AV] Samsung Soundbar…`, postfixes `J-Series`, `K-Series`, `M-Series`, etc.).
- Aucun code PIN applicatif : l'appairage est celui du stack Android.

---

## 4. Format des trames

### 4.1 Trame de requête

```text
+------+------+------+------+---------------------+
| 0xFF |  GG  |  LL  |  OO  |  DATA (LL-1 octets) |
+------+------+------+------+---------------------+
```

- `FF` : octet de synchronisation (`-1` en Java).
- `GG` : groupe / famille de commande (`0x06` à `0x0D`).
- `LL` : dans les trames normales, **nombre d'octets qui suivent `LL`** : l'opcode `OO` + les paramètres. Exemples : `LL=02` ⇒ opcode + 1 octet de données ; `LL=03` ⇒ opcode + 2 octets.
- `OO` : opcode de commande dans le groupe.
- `DATA` : paramètres, souvent un octet, parfois deux, parfois 30 (présélections tuner).

Le constructeur générique `ah.a(int group, int len, int opcode, int... data)` (`controller/b/e.java`) produit exactement `[FF, group, LL, opcode, data…]`.

**Exemple** : `a(11, 2, 32, 1)` → `FF 0B 02 20 01`. Groupe `0x0B` (télécommande), `LL=02`, opcode `0x20` (32), paramètre `01`.

**Exemples avec paramètres dynamiques** :

- `REQUEST_SWITCH_SOURCE(1)` → `FF 0B 02 67 01`
- `REQUEST_SWITCH_SOURCE(6)` → `FF 0B 02 67 06`
- `VOLUME_UP` → `FF 0B 03 7F 01 01`
- `VOLUME_DOWN` → `FF 0B 03 7F 01 00`
- `VOLUME_QUERY` → `FF 0B 02 7F 00`

### 4.2 Checksum

- **Aucun checksum** sur les commandes normales de la table (`a(...)`).
- Un XOR est présent dans deux builders particuliers, `ACK` et `REQUEST_TITLE`, sur les octets `[LL, OO, DATA…]`. Exemple `ACK(arg)` : `FF 0A 03 00 arg 00 00 (03 ^ 00 ^ arg ^ 00 ^ 00)`.
- Le code générique prévoit aussi un chemin « paramètre booléen + XOR » si `OO ∈ 0x40..0x46` (`bV[3] >= 64 && <= 70`), mais aucune entrée de la table n'utilise cet opcode.
- `ACK` et `REQUEST_TITLE` ne sont appelés nulle part dans l'UI 1.5.16 : ils sont documentés pour complétude, pas comme mécanisme général.

### 4.3 Réception et corrélation des réponses

`SocketReceiveTask.c()` (`controller/io/h.java`) :

1. lit octet par octet jusqu'à trouver `0xFF` ;
2. lit les **3 octets suivants** dans `c[1..3]` : `GG`, `LL`, `OO` ;
3. choisit le parseur de réponse par le couple **`(GG, OO)`** (`ResponseType.a(byte, byte)`), en ignorant `LL` pour la sélection ;
4. le parseur lit ensuite le reste du flux selon un format fixe ou déduit de `LL`.

Conséquence importante : **la longueur `LL` n'est pas utilisée pour délimiter les réponses**. Une réponse peut avoir un `LL` cohérent avec le nombre d'octets restants, mais le parseur ne s'en sert pas (sauf quelques cas particuliers, comme `SYSTEM_INFO` où `LL-5` donne la longueur du nom de modèle, ou `SWITCH_SOURCE` où `LL==3` indique la présence d'un octet `sourceExtra`). Pour toute implémentation Linux, il faut donc lire selon le format attendu de chaque réponse, pas « lire LL octets ».

Les parseurs travaillent sur un flux `InputStream` non bufferisé ; un octet `0xFF` peut apparaître dans les données binaires (volume, index, etc.), mais le lecteur ne cherche `0xFF` qu'au début d'une nouvelle trame, une fois la trame précédente entièrement consommée.

### 4.4 Types de réponses

Le détail des 32 types est dans `commands.json` (`responses`) et résumé au § 7. La réponse commence par `FF | GG | LL | OO | payload…`, avec les mêmes `GG`/`OO` que la requête (sauf réponses non sollicitées).

---

## 5. Initialisation, identification et états

### 5.1 `APP_START` et `SYSTEM_INFO`

`APP_START` (`FF 08 02 01 01`, groupe `0x08`, opcode `0x01`, paramètre `0x01`) est envoyé à l'ouverture de `MainActivity` lorsque les informations système ne sont pas encore chargées (`MainActivity.java:310`). Il déclenche la réponse `SYSTEM_INFO_RESPONSE` (`GG=0x08`, `OO=0x64`).

Format de `SYSTEM_INFO_RESPONSE` d'après le parseur (`a/b/d.java:158-220`) :

```text
FF 08 LL 64  ?? ?? ??  product
```

- 3 octets sont ignorés, puis `product` (`u8`).
- Si `product == 0` (GIGA) : `module_id u8`, octet de flags, `buyer_code u8`, `MPEC_version u16 BE`.
  Les flags sont décodés en : incrément de volume (50 ou 30), support AM, nombre d'USB (1 ou 2), nombre de lumières (2 ou 4), nombre d'AUX (1 ou 2), pas de fréquence FM (50/100), pas de fréquence AM (9/10).
- Si `product == 1` (soundbar) : `ModelName` de `LL - 5` octets, lu jusqu'au caractère `|` (`0x7C`) ou la fin.

L'application mémorise `Product` et `ModelName` et les utilise pour adapter l'interface.

### 5.2 Détection HW-K450

D'après `InitApplication.java` :

- `u()` : est une soundbar si `Product == 1` (`v()`), ou, avant identification, si le nom Bluetooth mémorisé commence par `[Samsung] Soundbar` ou `[AV] Samsung Soundbar`.
- `H()` : retourne `false` si `Product == 1` et que le modèle est `null` ou contient `HW-J` ou `HW-K`. Pour la HW-K450 (`HW-K450`), `H() == false`.
- `G()` : retourne `false` pour les modèles contenant `J430`, `J370`, `J350`, `J250`, `K360`, `M360`, `N300`, `N360` ; `K450` n'est pas dans cette liste, donc `G() == true` (HDMI proposé).
- `B() = !H()` : TV SoundConnect n'est pas proposé en tête de liste pour HW-K.

Liste de sources construite par `MusicFragment` (`controller/mylist/o.java:297-333`) pour une soundbar (`v() == true`) :

```text
D.in   → 1
AUX    → 19
Mobile → 6
USB    → 3
HDMI   → 4 (si G())
```

Pour `H() == false`, la liste ne contient ni `Bluetooth` (64) ni `TV SoundConnect` en tête. La HW-K450 n'a donc, dans l'application, que **D.IN, AUX, Mobile, USB et HDMI** comme sources sélectionnables. Le mapping est le même en 1.3.7 (`controller/mylist/be.java`) ; seul l'ajout de la source 64 « Bluetooth » distingue 1.5.16.

> **Certitude** : logique de code élevée. Le `ModelName` effectivement renvoyé par une HW-K450 n'a pas été capturé ; il pourrait être `HW-K450…` avec un suffixe. La correspondance `contains("HW-K")` reste valable pour tout suffixe.

### 5.3 Alimentation Bluetooth de la barre

`SettingActivity` propose un interrupteur « BT power on » :

- lecture : `REQUEST_CURRENT_BT_POWER_MODE` → `FF 08 03 9D 10 00` ;
- activation : `BLUETOOTH_POWER_ON` → `FF 08 03 9D 00 01` ;
- désactivation : `BLUETOOTH_POWER_OFF` → `FF 08 03 9D 00 00` ;
- réponse `CUR_BT_POWER_MODE_RESPONSE` : `FF 08 LL 9D 00 mode` (mode `1` = on).

C'est ce réglage qui conditionne le maintien/réveil Bluetooth de la barre. L'application l'affiche pour tous les appareils (`SettingActivity.java:127-176, 288-299`).

### 5.4 Mise hors tension et fin de session

- `POWER` : `FF 0B 02 20 01` (groupe `0x0B`, opcode `0x20`). L'UI ne l'envoie qu'après une boîte de dialogue de confirmation « power off » (`controller/b/a.java:571-593`) ou via le bouton « Skip » de l'écran d'appairage (`BTConnectInitActivity.java:157`).
- Il n'existe **aucune commande d'allumage explicite** dans la table.
- Une réponse `CUR_GET_CONNECTION_STATE` (`FF 08 LL 01 …`, payload `00`) est interprétée comme `SET_POWER_OFF` : l'app nettoie la session, arrête A2DP et revient à l'état déconnecté. Le même en-tête `08/01` que `APP_START`/`APP_END` porte ici le payload `00` ; il est vraisemblable que la barre émette cette trame en s'éteignant, mais le lien avec la commande `POWER` n'est pas démontré par le code.

### 5.5 Séquence A2DP / source « Mobile »

1. `MusicFragment` envoie `REQUEST_SWITCH_SOURCE(6)` quand l'utilisateur choisit « Mobile ».
2. À la réception de la réponse `SWITCH_SOURCE` avec `sourceType == 6`, `InitApplication` appelle `BluetoothAudioOperator.b()` si A2DP n'est pas déjà connecté (et si le statut n'est pas déjà 6/7).
3. À la connexion A2DP (`STATE_CONNECTED`), l'app :
   - passe le volume média Android au maximum (`getStreamMaxVolume(3)` puis `setStreamVolume(3, max, …)`) ;
   - émet un broadcast **local** `SWITCH_SOURCE_ACTION` avec `sourceType=6` (pas de trame SPP) ;
   - met à jour son UI.
4. Tant que A2DP est connecté, les boutons volume/mute de l'app pilotent le **volume média Android** (`AudioManager`) plutôt que d'envoyer les commandes SPP de volume. En cas d'échec ou d'absence d'A2DP, elle envoie `VOLUME_UP`/`VOLUME_DOWN` par SPP.

---

## 6. Catalogue des commandes

Le catalogue exhaustif (151 entrées, y compris les commandes GIGA/tuner non pertinentes pour la K450) est dans [`commands.json`](commands.json). Chaque entrée porte la trame, les paramètres, la réponse attendue (`response`, `null` si non documentée), le niveau de confiance de la trame (`frame_confidence`) et le niveau de confiance du support HW-K450 (`k450_support_confidence`). Les tableaux ci-dessous donnent les commandes utiles à la soundbar et les commandes explicitement demandées.

### 6.1 Sélection de source

| Commande | Trame | Paramètres | Réponse / remarque | Certitude |
|---|---|---|---|---|
| `REQUEST_SWITCH_SOURCE` | `FF 0B 02 67 ss` | `ss` = ID de source (table ci-dessous) | `SWITCH_SOURCE_COMMAND_RESPONSE` : `FF 0B LL 67 ss` | **Élevée** |
| `REQUEST_SWITCH_SOURCE` (tuner) | `FF 0B 03 67 12 ee` | `ee` = 0 FM, 1 AM | réponse avec `sourceExtra` | Élevée |
| `SOURCE` | `FF 0B 03 67 90 00` | aucun (0x90 = 144) | passe à la source suivante ; réponse `SWITCH_SOURCE` | Élevée (bouton Source de la télécommande) |
| `GET_CURRENT_SOURCE` | `FF 0B 03 67 A0 00` | aucun (0xA0 = 160) | réponse `SWITCH_SOURCE` | Moyenne : présente, aucun appel UI direct trouvé |
| `SWITCH_TUNER_FM` / `_AM` | `FF 0B 03 67 12 00` / `…01` | tuner | hors soundbar | Élevée |

**Identifiants de source (`sourceType`)** — table `Tools.a(int)` (`b/d.java:119-155`) et `MusicFragment.f(String)` (`controller/mylist/o.java:442-482`) :

| ID | Libellé app | K450 | Remarque |
|---:|---|---|---|
| 0 | `AUX` | possible en réponse | alias/ancienne valeur ; le sélecteur envoie 19 pour AUX |
| **1** | **`D.in`** | **oui** | **D.IN / optique — `FF 0B 02 67 01`** |
| 2 | `CD` | non | GIGA |
| **3** | **`USB`** | **oui** | soundbar |
| **4** | **`HDMI`** | **oui** | proposé pour HW-K450 |
| **6** | **`Mobile`** | **oui** | **audio Bluetooth A2DP — `FF 0B 02 67 06`** |
| 7 | `TV SoundConnect` | non (masqué pour HW-K) | modèles plus récents |
| 10 | `D.in` | alias de réponse | jamais envoyé par le sélecteur (le sélecteur utilise 1) |
| 17 | `AUX2` | non | GIGA avec 2 entrées AUX |
| 18 | `Tuner` | non | radio |
| **19** | **`AUX` / `AUX1`** | **oui** | **le sélecteur envoie `0x13` (19) pour AUX** |
| 49 | `USB1` | non | GIGA |
| 50 | `USB2` | non | GIGA |
| 64 | `Bluetooth` | non (masqué pour HW-K) | ajouté en 1.5.16, absent de 1.3.7 |

> **D.IN** : l'application Samsung documente officiellement la sélection directe de D.IN pour la HW-K450 ; le code montre que cela passe par `REQUEST_SWITCH_SOURCE(1)`. C'est l'élément le plus solidement établi du protocole.

### 6.2 Alimentation

| Commande | Trame | Paramètres | Remarque | Certitude |
|---|---|---|---|---|
| `POWER` | `FF 0B 02 20 01` | `01` | demande de mise hors tension (UI avec confirmation) ; pas de commande d'allumage | Élevée pour les octets ; moyenne pour l'effet exact |
| `BLUETOOTH_POWER_ON` | `FF 08 03 9D 00 01` | `01` | active l'alimentation Bluetooth | Élevée |
| `BLUETOOTH_POWER_OFF` | `FF 08 03 9D 00 00` | `00` | coupe l'alimentation Bluetooth | Élevée |
| `REQUEST_CURRENT_BT_POWER_MODE` | `FF 08 03 9D 10 00` | — | réponse `FF 08 LL 9D 00 mode` (1 = on) | Élevée |
| `APP_START` | `FF 08 02 01 01` | `01` | démarre la session / demande `SYSTEM_INFO` | Élevée |
| `APP_END` | `FF 08 02 01 00` | `00` | jamais appelée par l'UI 1.5.16 ; même en-tête que la notification d'extinction | Moyenne |

### 6.3 Volume et mute

| Commande | Trame | Paramètres | Réponse / remarque | Certitude |
|---|---|---|---|---|
| `REQ_CUR_VOLUME` | `FF 0B 02 7F 00` | — | `CUR_VOLUME_RESPONSE` : `FF 0B LL 7F 00 cur total` | Élevée |
| `VOLUME_UP` | `FF 0B 03 7F 01 01` | `01` = +1 cran | pas de réponse dédiée ; relire avec `REQ_CUR_VOLUME` | Élevée |
| `VOLUME_DOWN` | `FF 0B 03 7F 01 00` | `00` = -1 cran | idem | Élevée |
| `MUTE` | `FF 0B 02 74 00` | aucun | bascule (toggle) ; pas de réponse dédiée | Élevée pour la trame ; moyenne pour « toggle » |
| `REQ_CUR_MUTE` | `FF 0B 03 74 10 00` | — | `CUR_MUTE_RESPONSE` : `FF 0B LL 74 00 mute` (`00`/`01`) | Élevée |
| `MIC_VOLUME_UP/DOWN` | `FF 0B 03 70 05 01/00` | — | volume micro (GIGA karaoké), hors soundbar | Élevée |

**Volume absolu** : **aucune commande de réglage absolu n'est présente dans l'application**. La table ne contient que `+1`, `-1`, la lecture du volume et le mute. La trame `FF 0B 02 7F 00` est une **requête de lecture** ; l'envoyer avec un autre dernier octet (`FF 0B 02 7F xx`) est une hypothèse non validée et ne doit pas être présentée comme un réglage absolu.

**Articulation SPP / A2DP** : en source `Mobile` avec A2DP connecté, l'app ajuste le volume média Android (`STREAM_MUSIC`), ce qui est transporté par A2DP (volume absolu A2DP) ; en SPP seul ou sur les autres sources, elle envoie `VOLUME_UP/DOWN`. Un appui long sur les boutons volume répète la commande toutes les 100 ms (`controller/mylist/c.java:440-460`).

### 6.4 Lecture / transport

| Commande | Trame | Réponse | Remarque | Certitude |
|---|---|---|---|---|
| `PLAY_PAUSE` | `FF 0B 02 04 00` | état via `CUR_PLAY_STATUS`/`PLAYBACK_STATUS` | bascule lecture/pause | Élevée |
| `STOP` | `FF 0B 02 03 01` | — | arrêt | Élevée |
| `F_SKIP` | `FF 0B 02 05 00` | `PLAYBACK_NEXT` (payload `00`) | piste suivante | Élevée |
| `R_SKIP` | `FF 0B 02 06 00` | `PLAYBACK_PREVIOUS` (payload `00`) | piste précédente | Élevée |
| `SCAN_FF` | `FF 0B 02 07 00` | — | avance rapide | Élevée |
| `SCAN_FR` | `FF 0B 02 08 00` | — | retour rapide | Élevée |
| `TOGGLE_REPEAT_MODE_REMOTE` | `FF 0B 03 19 00 00` | `CUR_REPEAT_RESPONSE` | bouton Repeat de la télécommande | Élevée |
| `TOGGLE_REPEAT_MODE` | `FF 0B 03 19 00 01` | `CUR_REPEAT_RESPONSE` | bascule répétition (lecture média) | Élevée |
| `REQ_CUR_REPEAT` | `FF 0B 03 19 10 00` | `CUR_REPEAT_RESPONSE` (`FF 0B LL 19 raw`) | lecture du mode | Élevée |
| `REPEAT_A_TRACK` / `_FOLDER` / `_SHUFFLE` / `_OFF` / `_ALL` | `FF 0B 02 19 01/03/04/07/09` | `CUR_REPEAT_RESPONSE` | modes directs | Élevée |
| `REQ_NOW_PLAYING_TIME_ONCE` | `FF 0D 02 04 00` | `NOW_PLAYING_TIME` | durée + position, une fois | Élevée |
| `REQ_NOW_PLAYING_TIME_REPEAT` | `FF 0D 02 04 01` | `NOW_PLAYING_TIME` | active le rafraîchissement périodique | Élevée |

Mapping des valeurs de répétition dans le parseur (`CUR_REPEAT_RESPONSE`) : `raw 1 → 1`, `3 → 2`, `4 → 4`, `9 → 3`, autres → `0`.

### 6.5 Son, EQ, basses, modes

La table contient un groupe `0x0A` (effets audio) très riche, mais **l'interface soundbar n'expose pas les réglages de son** : ces commandes sont utilisées par les écrans GIGA (`controller/party/*`) ou par la télécommande SAT/GIGA (`controller/b/b.java`). Il faut donc distinguer « présente dans l'APK » de « supportée par la HW-K450 ».

| Commande | Trame | Usage dans l'app | Pertinence K450 | Certitude |
|---|---|---|---|---|
| `WOOFER` | `FF 0A 03 DA 24 00` | bouton `btn_rm_woofer` de la télécommande SAT/GIGA | **non démontrée** ; seule commande « basses/woofer » | Élevée pour la trame, faible pour le support K450 |
| `SOUND_MODE` | `FF 0A 03 DA 20 00` | `btn_rm_sound_mode` (SAT/GIGA) | non démontrée | idem |
| `SURROUND_MODE` | `FF 0A 03 DA 30 00` | `btn_rm_surround_mode` (SAT/GIGA) | non démontrée | idem |
| `NIGHT_MODE` | `FF 0A 03 DA 25 00` | `btn_rm_nightmode` (SAT/GIGA) | non démontrée | idem |
| `GIGA_TOGGLE` | `FF 0A 03 DA 10 02` | bouton GIGA (masqué pour soundbar dans les réglages) | GIGA | Élevée |
| `FOOTBALL_MODE_TOGGLE` | `FF 0A 03 DA 05 00` | mode football | GIGA/party | Élevée |
| `TOGGLE_DSP_EQ` | `FF 0A 04 DA 01 00 01` | bascule EQ DSP | GIGA | Élevée |
| `TOGGLE_PRESET_EQ` | `FF 0A 04 DA 01 00 02` | bouton Preset EQ | GIGA | Élevée |
| `TOGGLE_USER_EQ` | `FF 0A 04 DA 01 00 03` | bouton User EQ | GIGA | Élevée |
| `DSP_EQ_CHANGED` | `FF 0A 04 73 01 band (level+6)` | réglage d'une bande d'EQ | GIGA | Élevée |
| `EQ_MOVE_TO_SELECTED_MODE` | `FF 0A 04 DA 01 03 preset` | sélection d'un préréglage EQ | GIGA | Élevée |
| `RESET_EQ_VALUE` | `FF 0A 02 73 03` | remise à zéro EQ | GIGA | Élevée |
| `SAVE_TO_USER_EQ_MODE` | `FF 0A 03 73 02 01` | sauvegarde EQ utilisateur | GIGA | Élevée |
| `CHANGE_EQ_MODE_PRE/NEXT` | `FF 0A 03 DA 01 01/02` | préréglage précédent/suivant | GIGA | Élevée |
| `CURRENT_MODE_TONE` | `FF 0A 03 DA 00 06` | lecture des tons/EQ | GIGA | Élevée |
| `AUDIO_CURRENT_MODE` | `FF 0A 03 DA 00 mode` | lecture de l'état audio (1 EQ, 2, 3 DJ, 5 football) | GIGA | Élevée |
| `DSP_EQ` / `GIGA_SOUND` | `FF 0A 03 DA 01/02 value` | réglages directs (variantes) | GIGA | Élevée |

**Conclusion sur les basses** : aucune commande de niveau de basses (pas, gain, valeur) n'est identifiable. `WOOFER` est un bouton de la télécommande SAT/GIGA ; rien ne prouve qu'il soit interprété par la HW-K450. Une intégration HW-K450 doit se limiter, dans un premier temps, à ce qui est démontré : sources, power, volume relatif, mute, transport.

### 6.6 Lecture d'état et listes

| Commande | Trame | Réponse | Remarque |
|---|---|---|---|
| `APP_START` | `FF 08 02 01 01` | `SYSTEM_INFO_RESPONSE` | modèle + type d'appareil |
| `REQ_CUR_VOLUME` | `FF 0B 02 7F 00` | `CUR_VOLUME_RESPONSE` | volume courant / total |
| `REQ_CUR_MUTE` | `FF 0B 03 74 10 00` | `CUR_MUTE_RESPONSE` | mute 0/1 |
| `REQUEST_CURRENT_BT_POWER_MODE` | `FF 08 03 9D 10 00` | `CUR_BT_POWER_MODE_RESPONSE` | BT on/off |
| `REQ_CUR_REPEAT` | `FF 0B 03 19 10 00` | `CUR_REPEAT_RESPONSE` | répétition |
| `REQ_NOW_PLAYING_TIME_*` | `FF 0D 02 04 00/01` | `NOW_PLAYING_TIME` | durée / position |
| `REQUEST_CURRENT_TRACK_INFO` | `FF 0D 02 05 tt` | `REQUEST_CUR_TRACK_RESPONSE` | morceau courant, métadonnées |
| `REQUEST_TRACK_TOTAL_NUMBER` | `FF 0D 01 03` | `REQUEST_TRACK_TOTAL_NUMBER_RESPONSE` | nombre de morceaux |
| `REQUEST_TRACK_LIST_INFO` | `FF 0D 02 01 tt` | `TX_SONG` | liste par pages |
| `GET_CURRENT_SOURCE` | `FF 0B 03 67 A0 00` | `SWITCH_SOURCE_COMMAND_RESPONSE` | lecture source (non appelée directement) |

`tt` (audioType) : `1` Mobile, `2` CD, `3` USB, `49` USB1, `50` USB2. Les appels UI utilisent aussi `0`, `1`, `2`, `3` pour `REQUEST_CURRENT_TRACK_INFO` (0 = index courant, 1/2/3 = variantes de métadonnées).

### 6.7 Autres commandes présentes

- Tuner : `REQ_CUR_FREQ`, `MOVE_TO_FREQ`, `REQ_PRESET`, `CHANGE_PRESET_INFO`, `TUNER_MODE_TOGGLE`, `TUNNING_MO_ST`, `TUNING_FREQ_*`, `REQUEST_TUNER_ALL_STATUS`.
- USB/CD : `FILE_SEARCH`, `FOLDER_UP/DOWN`, `MEMORY`, `DELETE`, `SLEEP`, `MY_LIST_*`, `TRACK_RIPPING`, `FULL_CD_RIPPING`, `REC_SPEED`, `ENTER`.
- GIGA/party : `TEMPO_*`, `NON_STOP_RELAY`, `BEAT_WAVING_*`, `BEATWAVING1`, `DJ_*`, instruments (`FF 09 04/05 E8 …`), football (`FF 06 … E8 …`), `AMP_MUTE_CONTROL`.
- `PLAY_SELECTED_SONG`, `PLAY_SELECTED_SONG_SWITCH`, `REQUEST_TRACK_SPECIFIC_INFO`, `REQUEST_TRACKS_BY_START_NMUMBER`, `REQUEST_PLAY_SELECTED`.

Toutes les trames sont dans `commands.json`.

---

## 7. Format des réponses (synthèse)

| Type (`ResponseType`) | `(GG, OO)` | Payload lu après l'en-tête `FF GG LL OO` | Effet dans l'app |
|---|---|---|---|
| `SWITCH_SOURCE_COMMAND_RESPONSE` | `0B, 67` | `sourceType u8`, `[sourceExtra u8 si LL==3]` | met à jour la source ; `sourceExtra==1` = AM |
| `CUR_VOLUME_RESPONSE` | `0B, 7F` | octet ignoré, `cur u8`, `total u8` | volume courant / max |
| `CUR_MUTE_RESPONSE` | `0B, 74` | octet ignoré, `mute u8` | mute 0/1 |
| `CUR_REPEAT_RESPONSE` | `0B, 19` | `raw u8` | type de répétition |
| `PLAYBACK_NEXT` / `PLAYBACK_PREVIOUS` | `0B, 05` / `0B, 06` | 1 octet (doit valoir 0) | acquittement transport |
| `SYSTEM_INFO_RESPONSE` | `08, 64` | 3 octets ignorés, `product u8`, puis selon product (voir § 5.1) | modèle/type d'appareil |
| `CUR_BT_POWER_MODE_RESPONSE` | `08, 9D` | octet ignoré, `mode u8` | BT on/off |
| `CUR_GET_CONNECTION_STATE` | `08, 01` | 1 octet ; `00` → extinction | `SET_POWER_OFF` |
| `AUDIO_EFFECT` | `0A, DA` | `eqMode, gigaSound, djEffect1, djEffect2, football, 5 x bande EQ` (bande = octet − 6) | état sonore complet |
| `TONE_EQ_VALUE` | `0A, 73` | `type` ; `1`: bande, niveau−6 ; `2`: freqBand, freqValue | valeur EQ/tonalité |
| `BEAT_WAVING_MODE` | `09, 8F` | flag 0, `mode u8` | mode Beat Waving |
| `NOW_PLAYING_TIME` | `0D, 82` | `[h,m,s]` total (3 u8) + `[h,m,s]` courant (3 u8) | durée / position |
| `CUR_PLAY_STATUS_RESPONSE` | `0D, 83` | octet ignoré, `status u8` | `isPlaying = ((status>>5)&3)==1` ; `discStatus=(status>>2)&7` |
| `NOW_PLAYING_MODE` | `0D, 84` | octet ignoré, `playMode u8`, `repeatRaw u8` | mode lecture + répétition |
| `PLAYBACK_STATUS_RESPONSE` | `0D, 85` | octet ignoré, `playStatus u8` | statut générique |
| `REQUEST_CUR_TRACK_RESPONSE` | `0D, 05` | flag 0 : `currentTrack u8` ; flag 1 : index u16 LE, folderLen u16 LE, titleLen u16 LE, folderAddr 4 u8, folder, title | morceau courant |
| `REQUEST_TRACK_TOTAL_NUMBER_RESPONSE` | `0D, 03` | `audioType u8`, `total u16 LE` | nombre de morceaux |
| `TX_SONG` | `0D, 01` | flag + structure variable (0–8) | listes USB/CD/Mobile |
| `FILE_SEARCH_DONE_RESPONSE` | `0D, 06` | `source u8` | fin de recherche |
| `QUEUE_MODE_PlAY_PRE_OR_NEXT` | `0D, 15` | octet ignoré, `mode u8` | file de lecture |
| `TVSC_INFO_RESPONSE` | `07, 07` | `param1` (220/221) + status ou nom | TV SoundConnect |
| `NEED_UPDATE` | `0D, 00` | 2 octets ignorés | mise à jour |

Points d'attention pour un parseur Linux :

- Les chaînes de `TX_SONG` et des réponses « morceau » ont un encodage à préfixe : `00`/`03` → ASCII/UTF-8 à partir de l'octet 1, `01 FF FE` → UTF-16LE à partir de l'octet 3, `01 FE FF` → UTF-16BE, `02` → UTF-16BE à partir de l'octet 1. Dans les réponses `REQUEST_CUR_TRACK_RESPONSE` / `TX_SONG`, les longueurs et index sont en **little-endian**, alors que `SYSTEM_INFO` (GIGA) et le tuner status lisent certains champs en **big-endian**. Ce n'est pas homogène : suivre chaque parseur.
- `CUR_PLAY_STATUS`, `CUR_VOLUME`, `CUR_MUTE`, `CURRENT_TUNER_STATUS`, etc. commencent par un octet ignoré avant la valeur utile.
- `LL` n'est pas une longueur de trame fiable pour le parseur de réception ; lire exactement ce que le parseur attend.

---

## 8. Diffusion audio : ce que fait réellement l'application

### 8.1 A2DP standard, pas de flux PCM sur SPP

- Le flux audio est **entièrement délégué au stack Bluetooth Android** via le profil A2DP. L'app ne fait qu'ouvrir/fermer le profil (`BluetoothA2dp.connect` / `disconnect` par réflexion) et surveiller son état.
- `MediaPlayer` (`a/d/f.java`) lit les fichiers locaux du téléphone et les envoie à la sortie audio par défaut (A2DP). Il n'y a **aucun `AudioTrack` alimenté par un flux réseau**, ni écriture de PCM dans le `SocketTransferTask`.
- `AudioTrack.getMinBufferSize` n'apparaît que dans `a/b/a.java` (`AudioParameter`), une classe de paramètres d'audio (44,1 kHz, 16 bits, stéréo) qui n'est instanciée nulle part dans le chemin A2DP.
- `RecordDataService` (`controller/io/RecordDataService.java`) utilise `AudioRecord` à 8 kHz mono 16 bits et est déclaré dans le manifeste des deux versions, mais aucun appel `startService`/`bindService` n'a été trouvé dans 1.5.16 ; il semble s'agir de code mort ou d'un vestige GIGA. Il ne transporte pas l'audio vers la barre.
- La bibliothèque native `libapm.so` de 1.3.7 (WebRTC SPL) n'est référencée par aucun code Java et n'a aucun rôle démontré dans le SPP.

### 8.2 Gestion de la connexion audio

| Étape | Comportement de l'app |
|---|---|
| Découverte / appairage | Bluetooth classique + `createBond` |
| Connexion commande | SPP RFCOMM UUID 1101 (canaux 1/2 en repli) |
| Connexion audio | `BluetoothA2dp.connect(device)` par réflexion après sélection de `Mobile` (6) |
| Réveil | La connexion ACL/A2DP d'un appareil appairé peut réveiller la barre et la basculer en Bluetooth (comportement documenté Samsung, non simulé ici) |
| Lecture | `MediaPlayer` local → route A2DP ; ou musique d'une app tierce |
| Volume | `AudioManager` flux 3 (MUSIC) : `setStreamVolume`, `setStreamMute`, `adjustStreamVolume` |
| Déconnexion A2DP | À la sortie de l'app / au kill du service ; par broadcast ou callback de profil |
| Déconnexion SPP | À la sortie de l'app, à la perte ACL, ou lors du nettoyage de session |

### 8.3 Indépendance des canaux

- SPP et A2DP sont deux profils Bluetooth distincts sur la même connexion ACL. Le code de l'application les ouvre simultanément et les pilote séparément (`a/b/c.java` vs `controller/io/b.java`).
- Le SPP n'est pas coupé quand A2DP est actif, et l'application peut envoyer des commandes SPP (source, transport, etc.) pendant la lecture A2DP.
- Inversement, l'application laisse A2DP connecté lorsqu'elle change de source (elle coupe seulement `MediaPlayer`), ce qui suggère qu'un lien A2DP inactif n'empêche pas D.IN. **À confirmer** : la barre peut elle-même imposer des règles (bascule automatique sur A2DP, mise en veille, etc.).

---

## 9. Comparaison 1.3.7 ↔ 1.5.16

| Aspect | 1.3.7 (mars 2016) | 1.5.16 (mars 2019) |
|---|---|---|
| Package / version | `com.samsung.samsungband` 1.3.7 (7) | même package, 1.5.16 (1516) |
| Android | minSdk 11, target 19 | minSdk 14, target 26 |
| Code | fortement obfusqué (`ah`, `a/b/c`…) | noms de classes plus parlants (`TransferCommand`, `ResponseType`, `BluetoothOperator`, `BluetoothAudioOperator`) |
| Bibliothèque native | `lib/armeabi/libapm.so` (WebRTC SPL) | aucune |
| Permission `RECORD_AUDIO` | présente | absente |
| Table de commandes | 150 commandes utiles, mêmes octets | mêmes 150 commandes, mêmes octets (vérifié sur les 110 modèles simples + les 39 builders dynamiques) |
| Sources sélectionnables | Mobile 6, D.in 1, USB 3, HDMI 4, USB1/2 49/50, AUX 19/17, CD 2, Tuner 18, TVSC 7 | idem + **Bluetooth 64** (non proposé pour HW-J/HW-K) |
| Détection soundbar | `Product=1` / nom `[Samsung] Soundbar` | idem + règles de modèles plus récentes (`HW-M/N/R`, `Q`, etc.) |
| Activité d'accueil | `WelcomeActivity` → … | ajout de `HomeActivity` |
| Source Bluetooth | absente | source 64 dans `Tools.a` et `MusicFragment.f` |

En pratique, pour la HW-K450, **les deux versions envoient les mêmes trames pour D.IN, Mobile, power, volume, mute, transport** ; 1.5.16 est simplement plus lisible et plus pratique comme référence de code.

---

## 10. Incertitudes et éléments à vérifier sur la barre

| Élément | Statut | Ce qui est démontré / ce qui manque |
|---|---|---|
| UUID SPP 1101, canaux 1/2 | **Démontré** (code) | Le canal effectivement utilisé par la HW-K450 n'est pas connu ; l'app essaie 1101 puis 1, 2 |
| Trames D.IN (`FF 0B 02 67 01`), Mobile (`…06`), HDMI, AUX, USB | **Démontré** (code) | La réponse réelle de la barre et le délai de bascule n'ont pas été mesurés |
| `POWER` = extinction | **Inféré** | L'UI l'utilise pour « power off » avec confirmation ; aucune preuve que la barre ne bascule pas plutôt en veille ou ne fasse pas un toggle |
| `POWER` / réveil | **Non démontré** | Aucune commande d'allumage dans l'app ; le réveil par A2DP/ACL est documenté Samsung mais pas analysé ici |
| Volume absolu | **Absent de l'app** | Ne pas supposer que `FF 0B 02 7F xx` règle le volume ; seule la lecture `…00` est utilisée |
| `MUTE` = toggle | **Inféré** | Trame sans paramètre, état relu par `REQ_CUR_MUTE` |
| `WOOFER`, `SOUND_MODE`, `SURROUND_MODE`, `NIGHT_MODE` sur K450 | **Non démontré** | Présentes dans la table et la télécommande SAT/GIGA, pas dans l'UI soundbar |
| EQ / GIGA / instruments / football sur K450 | **Peu probable** | Fonctions GIGA/party ; la soundbar masque le réglage GIGA |
| A2DP connecté pendant D.IN | **Hypothèse forte** | L'app ne déconnecte pas A2DP au changement de source ; la barre pourrait cependant imposer un comportement différent |
| Bascule automatique en BT à la reconnexion A2DP | **Confirmé par Samsung / l'utilisateur** | Non simulé ; prévoir une re-sélection D.IN après connexion |
| `LL` des réponses | **Partiellement démontré** | Le parseur ignore `LL` sauf cas particuliers ; ne pas s'en servir pour délimiter |
| `ACK` / `REQUEST_TITLE` | **Non utilisés** | Builders avec XOR présents, aucun appel UI trouvé |
| `GET_CURRENT_SOURCE` | **Non appelée** | Présente dans la table ; l'état de source vient des réponses de bascule |
| Nom exact du modèle HW-K450 | **À capturer** | Le code teste `contains("HW-K")` ; un nom tel que `HW-K450…` suffit |
| `libapm.so` | **Non lié** | Aucun appel Java ; bibliothèque WebRTC SPL probablement vestigiale/GIGA |

---

## 11. Références de code utiles

| Sujet | Fichier(s) 1.5.16 | Fichier(s) 1.3.7 |
|---|---|---|
| Table des commandes | `controller/b/e.java` | `controller/b/ah.java` |
| Émission / réception SPP | `controller/io/i.java`, `h.java`, `g.java` | `controller/io/o.java`, `n.java`, `m.java` |
| Socket RFCOMM | `a/b/c.java` | `a/b/b.java`, `a/b/c.java` |
| Réponses | `a/b/d.java` (+ `controller/io/j.java` pour `TX_SONG`) | `a/b/d.java` (+ `controller/io/*`) |
| A2DP | `controller/io/b.java` | `a/d/...`, `controller/io/*` |
| Sélection de source | `controller/mylist/o.java:442-482, 297-333, 565-567` | `controller/mylist/be.java` |
| Télécommande soundbar | `controller/b/a.java` (`RemoteActivity`) | `controller/b/a.java` (activité de télécommande) |
| Télécommande SAT/GIGA (modes son) | `controller/b/b.java` (`SATRemoteActivity`) | `controller/b/u.java` (`SATRemoteActivity`) |
| Modèle / flags | `controller/InitApplication.java:717-801` | `controller/InitApplication.java` |
| BT power | `controller/SettingActivity.java:127-176, 288-299` | `controller/SettingActivity.java` |

> Les documents [`FINDINGS.md`](FINDINGS.md) et [`ARCHITECTURE.md`](ARCHITECTURE.md) donnent respectivement la synthèse de faisabilité et les architectures recommandées.
