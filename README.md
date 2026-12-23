# ⚔️ MetalUpdate

MetalUpdate compare ta **collection de musique locale** avec la **discographie MusicBrainz** et te liste, artiste par artiste, les albums **trouvés** et les albums **manquants** — avec l'année de sortie de chaque album.

## Fonctionnalités

- 📂 **Choix du dossier à scanner** (sélecteur de dossier natif Windows ou saisie manuelle).
- 🎸 **Parsing de l'arborescence** : `Artiste / Artiste - Année - Album`.
  - Le titre et l'année sont lus en priorité dans `album.nfo` (format Jellyfin/Plex) s'il existe, sinon déduits du nom du dossier.
- 🔍 **Base de données MusicBrainz** : recherche d'artiste + albums studio, avec :
  - cache SQLite de 30 jours (`~/.metalupdate/cache.sqlite`) — pas de re-téléchargement inutile ;
  - throttling à ~1 requête/seconde (politique MusicBrainz) ;
  - retries avec backoff sur 5xx / erreurs réseau ;
  - **pré-vol** : bouton « Vérifier MusicBrainz » (et vérification automatique avant le scan) pour connaître l'état du serveur avant de lancer la comparaison ;
  - **derniers résultats persistés** : la dernière comparaison (terminée ou arrêtée) est enregistrée dans `~/.metalupdate/last_scan.json` et redonnée à l'ouverture — pas besoin de relancer le scan pour revoir tes albums manquants.
- 🧩 **Matching intelligent** : normalisation (accents, ponctuation) + similarité floue (rapidfuzz) + tolérance de ±2 ans sur l'année.
- 🚫 **Exclusions** : liste de sous-dossiers à ignorer (bouton « Exclure » directement sur un artiste).
- 🆕 **Artiste non reconnu** : cherche le bon nom dans MusicBrainz, choisis le bon artiste ; le choix est **mémorisé** (alias persisté).
- 🌐 **Page de résultats** : tous les artistes, avec compteur d'albums manquants ; clic sur un artiste → détail (trouvés, manquants, albums locaux absents de la base).

## Utilisation (sans rien installer)

1. Télécharge `MetalUpdate.exe` (dossier `dist/`, ou [releases](https://github.com/LockedInside/metalupdate/releases)).
2. Double-clique dessus → le navigateur s'ouvre sur `http://127.0.0.1:8321`.
3. Choisis ton dossier de musique, lance la comparaison, et consulte tes albums manquants.
4. Laisse le processus ouvert (icône dans la barre des tâches) tant que tu consultes les résultats.

## Développement

Prérequis : Python 3.10+.

```powershell
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python app.py
```

Puis ouvre http://127.0.0.1:8321.

### Construction de l'exécutable

```powershell
.venv\Scripts\activate
pyinstaller --onefile --name MetalUpdate --add-data "web;web" --hidden-import tkinter --hidden-import tkinter.filedialog app.py
```

L'exécutable est dans `dist/MetalUpdate.exe`.

## Architecture

```
app.py               # serveur Flask + routes API + job de scan en arrière-plan
core/
  scanner.py         # parcours du dossier, parsing « Artiste - Année - Album », album.nfo
  musicdb.py         # client MusicBrainz (recherche, discographies), cache SQLite, throttling
  matcher.py         # matching albums locaux ↔ base (rapidfuzz + tolérance ±2 ans)
  settings.py        # persistance (dossier, exclusions, alias) dans ~/.metalupdate
web/
  index.html         # page unique
  style.css          # thème sombre
  app.js             # logique UI (fetch API, rendu résultats, exclusions, alias)
```

### API locale (http://127.0.0.1:8321)

| Méthode | Route | Rôle |
|---|---|---|
| GET | `/api/state` | dossier, exclusions, état du scan |
| POST | `/api/root` | définir le dossier à scanner |
| POST | `/api/picker` | ouvrir le sélecteur de dossier natif |
| POST | `/api/exclusions` | mettre à jour la liste des exclusions |
| POST | `/api/scan` | lancer la comparaison (job en arrière-plan) |
| GET | `/api/scan` | statut du job + résultats au fil de l'eau |
| POST | `/api/artist/choose` | valider un artiste MusicBrainz pour un dossier |
| POST | `/api/artist/search` | recherche d'artistes MusicBrainz |

## Données & confidentialité

- Aucune donnée n'est envoyée ailleurs que vers l'API publique **MusicBrainz** (recherche d'artistes et titres d'albums).
- Ton dossier de musique est lu **localement** ; les noms de fichiers ne quittent pas ta machine.
- Cache et réglages : `~/.metalupdate/` (`cache.sqlite`, `settings.json`, `aliases.json`).

## Dépannage

- **Double-clic sur l'exé alors qu'il tourne déjà** : MetalUpdate détecte l'instance existante, ouvre la page déjà active et se ferme tout seul. Normalement rien à faire.
- **La page ne répond pas / « Aucun scan en cours côté serveur »** : une instance orpheline tient encore le port 8321 sans servir. Cherche `MetalUpdate.exe` dans le Gestionnaire des tâches, termine-le, puis relance.
- **Journal d'activité** : tout ce qui se passe (démarrage, scan, erreurs) est tracé dans `~/.metalupdate/metalupdate.log` (soit `C:\Users\<toi>\.metalupdate\metalupdate.log`). Envoie ce fichier si tu signales un bug.

## Limites connues

- Seuls les **albums** (type « Album ») de MusicBrainz sont pris en compte (pas les EP ni les singles) ; les enregistrements live (titres « AAAA-MM-JJ : lieu » / « Live in … ») sont exclus des « manquants ». Les box sets et rééditions regroupées de MusicBrainz peuvent apparaître : ce sont des faux négatifs possibles, à ignorer si besoin.
- Les artistes dont la discographie n'est pas dans MusicBrainz (très petits labels, bootlegs) apparaîtront en « non reconnu ».
- MusicBrainz peut renvoyer `503` (serveur chargé) : le **pré-vol** (bouton « Vérifier MusicBrainz », ou automatique au lancement du scan) te le signale d'avance ; si le scan part quand même, l'application retente quelques fois par artiste puis **l'arrête** avec un message clair après 3 artistes consécutifs en erreur (circuit d'arrêt). Relance quand MusicBrainz a repris ; les artistes déjà téléchargés sont en cache (30 jours) et seront instantanés.

## Licence

MIT — voir [LICENSE](LICENSE).
