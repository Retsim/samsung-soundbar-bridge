# Samsung Audio Remote / HW-K450 — dossier de rétro-ingénierie (archive de recherche)

> Ces documents sont l'analyse statique d'origine (en français) ayant servi de base au pont. Les chemins `apks/` et `jadx/` cités ci-dessous se rapportent à l'archive de recherche complète et ne sont pas nécessaires à l'exécution du projet.

Archive autonome pour reprise par un autre agent. Analyse **statique uniquement** : aucune barre HW-K450, aucune capture Bluetooth, aucun code d'intégration fonctionnel.

## Lire d'abord

1. [`PROTOCOL.md`](PROTOCOL.md) — protocole SPP/RFCOMM, format des trames, commandes, réponses, audio A2DP, différences 1.3.7 ↔ 1.5.16, incertitudes.
2. [`FINDINGS.md`](FINDINGS.md) — synthèse de faisabilité, traçabilité interface → octets, risques, plan de validation.
3. [`ARCHITECTURE.md`](ARCHITECTURE.md) — options d'architecture (runtime Linux unifié, Sendspin BT Bridge + SPP, Local Audio + SPP, BlueALSA, ESP32), recommandation.
4. [`commands.json`](commands.json) — catalogue exploitable par outillage : 151 commandes, 32 types de réponses, identifiants de sources, paramètres, confiance.

## Contenu de l'archive

| Chemin | Contenu |
|---|---|
| `PROTOCOL.md`, `FINDINGS.md`, `ARCHITECTURE.md`, `commands.json`, `README.md` | Livrables |
| `apks/` | APK 1.3.7 et 1.5.16, `SHA256SUMS` |
| `jadx/v137/`, `jadx/v1516/` | Code Java décompilé par JADX 1.5.7 |
| `jadxres/v137/`, `jadxres/v1516/` | Ressources décompilées (manifeste, XML, valeurs, images) |
| `support/manifest-*.txt` | Manifestes Android au format `aapt2 dump xmltree` |
| `support/jadx-*.log`, `jadxres-*.log` | Journaux de décompilation |
| `support/libapm.so` | Bibliothèque native extraite de 1.3.7 (WebRTC SPL, non référencée par le Java) |
| `support/gen_commands.py` | Script ayant généré `commands.json` depuis les sources décompilées 1.5.16 |
| `support/all_commands.json` | Sortie intermédiaire du parseur de commandes |

## Vérifications rapides

```bash
sha256sum -c apks/SHA256SUMS
python3 -m json.tool commands.json >/dev/null
```

## Faits à ne pas perdre de vue

- Commande **D.IN** : `REQUEST_SWITCH_SOURCE(1)` = `FF 0B 02 67 01`.
- Commande **Bluetooth/A2DP** : `REQUEST_SWITCH_SOURCE(6)` = `FF 0B 02 67 06`.
- Transport commande : **SPP/RFCOMM**, UUID `00001101-0000-1000-8000-00805f9b34fb`, repli canaux 1 puis 2.
- Audio : **A2DP standard**, canal séparé du SPP ; aucun PCM sur le SPP.
- Pas de volume absolu trouvé ; pas de réglage de basses démontré sur K450 ; `WOOFER`/`SOUND_MODE`/`SURROUND_MODE`/`NIGHT_MODE` ne sont utilisés que par la télécommande SAT/GIGA.
- `POWER` (`FF 0B 02 20 01`) est une demande d'extinction ; aucune commande d'allumage explicite.
- Tous les effets matériels (bascule D.IN, power, coexistence A2DP/SPP, réveil) restent **à valider sur la barre réelle**.
