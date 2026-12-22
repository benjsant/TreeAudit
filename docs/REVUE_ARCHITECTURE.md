# Relecture complète de l'architecture (décembre 2026)

Brouillon de travail, rempli au fil de la relecture. But de départ : tout remettre « dans le bon sens » avant de remplacer l'interface web par une application PySide6 (décision du mainteneur, 2026-12-22 ; version web gelée sur la branche `archive/web-v1`).

**Mise à jour du 2026-12-22 (D-076)** : l'application de bureau est abandonnée après la phase A ; les phases B et C plus bas n'auront pas lieu, et la conception proposée reste dans [CONCEPTION_BUREAU.md](CONCEPTION_BUREAU.md) comme trace. La version web reste l'interface, et `main` en est la suite : la phase A lui a donné une couche `app/` plus nette sans rien changer à ce qu'elle affiche. Les remarques sur la fenêtre ci-dessous sont gardées pour mémoire.

Cible visée, à valider :

- **moteur** (inchangé dans son rôle) : analyse, doublons, Ranger, archives, règles, index ;
- **couche d'application** (nouvelle, sans HTTP ni Qt) : ce qu'un écran demande et reçoit, en objets Python ; textes en français, formats, messages d'erreur pour l'utilisateur ; tâches de fond ;
- **interfaces** : la fenêtre PySide6 (processus sans accès aux fichiers audités), la ligne de commande ; le moteur dans un processus enfermé (bac à sable).

## Constats par fichier

### `web/pages.py` (871 lignes)

- Formats en français mêlés aux pages : `_date`, `_datetime`, `_age`, `_number`, `STATUS_LABELS`, `_ERRNO_REASONS` et `_reason`. Ils servent à toute interface : à sortir dans un module commun de présentation.
- Logique d'écran mêlée au HTTP : `analysis_title`, `analysis_where`, `path_prefix` (avec `root_display` d'`api.py`), `_disk_card` (`statvfs`), `_refused_disks`, la liste des analyses de l'accueil (disponibilité de la racine), le résumé des doublons du bilan, le regroupement et l'affichage de Ranger (`_grouped_by_subfolder`, `_copies_of`, catégories dépliées), le tri et les comptes des projets, le partage des règles par bande de confiance, la chaîne de recherche (formulaire → critères → compilation → description → recherche).
- Les erreurs sont des `HTTPException` avec un message français écrit au milieu de la logique : la couche d'application doit lever ses propres erreurs, chaque interface les affiche.
- `pages.py` importe d'`api.py` (`Config`, `Db`, `accepted_root`, `browse_root`, `root_display`) : deux modules d'interface couplés entre eux.
- Les ajustements de Ranger voyagent dans l'adresse de la page (`adjustments_from_query(request.query_params…)`) : à vérifier dans `organize/plan.py`, un format d'URL ne doit pas être celui du moteur.

### `web/api.py` (730 lignes)

- **Le chemin le plus sensible est dans l'interface** : la préparation des commandes proposées (`parasite_command`, `dupes_command`, `images_command`, `basket_command`) choisit les cibles, vérifie les numéros envoyés, applique la copie à garder, compose les avertissements et calcule la place libérée (`left_out`, `refused_warnings`). C'est du moteur (« quelle commande proposer pour cette sélection »), pas du web. À sortir en premier, avec ses tests, sans rien changer à `shellcmd`.
- Requêtes SQL écrites dans les routes (`start_photo_dates`, `start_archive_of_entry`, `entry_image` lisent `entry` directement) : elles reviennent à `db/`.
- L'aperçu d'une image (`entry_image`) refait la disponibilité de la racine, l'identité attendue et la lecture sûre : logique d'application, l'interface ne garde que l'affichage.
- `root_display`, `browse_root`, `accepted_root` : logique de racines (disponible maintenant, rafraîchie si un disque revient), à sortir ; `accepted_root` lit et modifie `request.app.state`.
- Les ajustements de Ranger renvoyés par la page sont du texte d'URL (`parse_qsl`, `urlencode`) et la tâche des dates garde une adresse web de retour (`back_to=/scans/…/organize?…`).
- Les signatures d'images sont calculées par la page et contrôlées ici (D-069) : dans l'application de bureau, il faudra décider qui décode (voir la conclusion).

### `web/jobs.py` (424 lignes)

- `JobManager` est déjà presque indépendant du web : une tâche à la fois, un thread, annulation, progression, résultat. C'est la bonne base de la couche d'application ; elle ne dépend du web que par `summaries` (à sortir aussi) et par les adresses de pages.
- `Job.snapshot()` met la progression en JSON : utile tel quel pour les échanges entre la fenêtre et le moteur enfermé.
- Les résultats portent des **adresses web** (`result_url`) : `CompactOutcome` et `DatesOutcome`. Une tâche devrait dire *ce qu'elle a produit* (une analyse, une recherche, un dossier de Ranger), chaque interface décide où aller.
- `_error_message` et les messages des tâches (« une tâche est déjà en cours… ») sont des textes pour l'utilisateur : au même endroit que les autres textes.

### Couplages au web dans le moteur

- `photos/runner.py` fabrique l'adresse d'une page web (`result_url=f"/scans/{scan_id}/organize?dir=…"`).
- `organize/plan.py`, `adjustments_from_query` : les ajustements de Ranger sont lus dans le format des formulaires web (`exclure`, `categorie_<id>`, `sous_<id>`, `nom_<catégorie>`, `ranger`, `choix`, `par_mois`). La validation (catégories connues, noms de dossiers propres, nombre borné) est bien du moteur ; la lecture de ce format est de l'interface web. À séparer : construire `Adjustments` directement, et garder un petit lecteur d'adresse pour le web.

### `web/queries.py`, `web/summaries.py`, `web/explorer.py`

- Rien de web dedans : lecture de l'index pour l'explorateur (`Node`, enfants, fil d'Ariane), résumés mis en cache du bilan, marques de l'explorateur, détails d'un élément, panier relu dans l'index. Ce sont des vues du moteur sur l'index : à déplacer tels quels (vers `db/` pour les requêtes, la couche d'application pour le reste).

### `web/live.py`, `web/app.py`

- L'état des racines (configuration, racines acceptées ou refusées, disques détectés, verrou de détection) vit dans `app.state` de FastAPI, et `refresh_roots` le modifie. Il faut un objet « racines en ce moment », sans FastAPI, partagé par les interfaces.

### `web/exports.py`, `web/search_form.py`

- La protection des CSV contre les formules, la construction des exports et des scripts de Ranger sont du moteur ; seules l'enveloppe HTTP et le formulaire `pydantic` sont du web.
- **Point de sécurité pour l'application de bureau** : aujourd'hui, c'est le navigateur qui enregistre un export ou un script téléchargé. Une fenêtre PySide6 qui enregistre un fichier là où l'utilisateur le choisit serait **TreeAudit qui écrit hors de ses dossiers**, peut-être sur un disque audité : contraire aux règles 1 et 12. Il faudra une règle : par exemple, enregistrer dans un dossier d'exports à TreeAudit (comme les archives, jamais dans une racine), ou passer par le portail de fichiers du bureau. À décider (nouvelle décision).

### `web/app.py`, `static/app.js`

- `app.state` est en fait **l'état de la session** : configuration, racines, disques détectés, tâches, dossier d'archives accepté ou non, arrêt. Il devient un objet de la couche d'application.
- `app.js` (734 lignes) porte de la logique d'écran à refaire en PySide6 : suivi des tâches, sélections et constructeurs de commandes, panier, oubli et compactage, aperçus. Le **panier est gardé dans le navigateur** (`localStorage`, par analyse) : dans l'application, il faut un endroit (l'index, ou la mémoire de la session).

### `cli/serve.py`, `cli/confinement.py`, `entry.py`

- `serve` construit l'état de la session (disques détectés, racines validées, dossier d'archives, détection en direct, arrêt) puis lance le serveur. Cette construction est la même pour la fenêtre : à sortir dans la couche d'application.
- **Deux processus sans `subprocess`** (règle 2) : la fenêtre ne peut pas lancer le moteur par `subprocess` ni `exec`. Voie compatible : `os.fork()` au tout début, avant que Qt ne crée ses threads ; l'enfant entre dans le bac à sable et sert le moteur, le parent devient la fenêtre ; ils parlent par une paire de sockets créée avant le fork (`socketpair`, déjà permis par le filtre seccomp). Le moteur n'a alors plus besoin d'écouter un port : son bac à sable peut **interdire tout le réseau** (aujourd'hui il écoute sur 127.0.0.1).
- `enter_sandbox` n'ouvre un port que pour `serve` : à revoir avec la nouvelle répartition (`confinement.py` est du code de sécurité, règle 17 : sonde et relecture obligatoires).
- `entry.run` (refus de root, dossier temporaire de SQLite avant tout import de `sqlite3`) reste valable ; le fork doit venir après ces deux étapes et avant tout import de Qt.

### Qui fait quoi, dans l'application de bureau

- **Moteur enfermé** (lit les disques, écrit l'index) : analyse, doublons, dates des photos, archives, sélecteur de dossiers (il liste des dossiers), détection des disques et leur occupation (`statvfs`), lecture des octets d'une image pour l'aperçu, et toutes les vues de l'index (bilan, explorateur, Ranger, recherche, commandes proposées).
- **Fenêtre** (aucun fichier audité ouvert) : affichage seulement ; tout nom de fichier en **texte brut** (Qt interprète le HTML d'un `QLabel` par défaut : `Qt.PlainText` partout, vérifié par un test), copie de la commande dans le presse-papiers.
- **Décodage des images** (aperçus, photos ressemblantes, D-069) : ni dans la fenêtre (non enfermée), ni dans le moteur (qui écrit l'index et prépare les commandes). Piste : un troisième processus, issu du moteur par `fork`, encore plus enfermé (aucune écriture), qui reçoit des octets et rend des pixels ou l'empreinte. À prototyper.

### Le moteur

- Sain dans l'ensemble : dépendances entre paquets fixées par `tests/unit/test_architecture.py`, le moteur n'importe jamais l'interface, peu de fonctions longues (la plus longue hors ligne de commande : `organize/subfolders.propose`, 108 lignes).
- `organize/plan.py` (976 lignes) mêle quatre sujets : le catalogue des catégories et extensions (environ 230 lignes de tables), les ajustements, les dates des photos, le planificateur. À découper en modules, sans changer le comportement.
- SQL hors de `db/` dans une quinzaine de modules. Pour les requêtes d'analyse réglées à la main (CTE récursives de Ranger, des règles, des projets ; parcours de l'identité des fichiers), c'est voulu et documenté. Les simples lectures écrites dans les pages et l'API (`entry` par numéro, détails, enfants d'un dossier) reviennent dans `db/`.
- Deux caches par fichier au même modèle (`db/images.py` et `db/photos.py` : `reuse_known`, `pending`, `save`) : ressemblance assumée, le SQL diffère ; un outil commun n'apporterait pas grand-chose.
- Textes pour l'utilisateur répandus dans une quinzaine de paquets (messages d'erreur levés là où l'erreur naît) : à garder ainsi, mais les **formats** (dates, tailles, nombres, états, raisons) vont dans un seul module.

### Ce que j'ai lu

- En entier : toute l'interface web (`pages.py`, `api.py`, `jobs.py`, `queries.py`, `summaries.py`, `search_form.py`, `live.py`, `app.py`, `exports.py` pour l'essentiel, `explorer.py` pour l'essentiel), `entry.py`, `cli/serve.py`, `cli/confinement.py`, la structure de `organize/plan.py`, `docs/ARCHITECTURE.md`, `tests/unit/test_architecture.py`.
- Par mesures et par la structure : le reste du moteur (fonctions longues, taille des modules, SQL hors de `db/`, noms en double, textes français). Ses algorithmes n'ont pas été relus ligne à ligne : ils ne changent pas avec l'interface, et ont déjà eu deux audits complets (novembre 2026) et la revue de sécurité V1.

## Plan proposé, une étape validée à la fois

### A. Ranger sans rien changer à ce que voit l'utilisateur

L'interface web continue de marcher, toute la suite de tests passe à chaque étape.

1. **Préparation des commandes** (le plus sensible) : de `web/api.py` vers une couche d'application `treeaudit/app/` (sélection par numéros, copie à garder, avertissements, place libérée), avec ses tests ; `shellcmd` ne bouge pas. **Fait le 2026-12-22** (D-075) : `app/commands.py`, erreurs de `app/errors.py` traduites en 404, 422 et 409 par le web ; `explorer.py` et `queries.py` sont passés dans `app/` dès maintenant (le panier en dépend) ; `queries.py` ira dans `db/` à l'étape 3. Le contrôle de `test_architecture.py` pour `app` (jamais FastAPI, Jinja2, pydantic ni Qt) est déjà en place.
2. **État de la session et tâches** : `app.state`, `live.py`, la construction de `serve`, `JobManager` vers `treeaudit/app/` ; les résultats des tâches disent ce qu'elles ont produit, plus d'adresses web (`photos/runner.py` compris). **Fait le 2026-12-22** (D-075) : `Session` dans `app/session.py` (l'ancien `web/live.py`), `app/jobs.py`, `app/summaries.py` ; la mise en JSON des tâches reste au web (`web/jobview.py`) ; la détection en direct du mode natif (`live_detection`) n'est plus construite dans `cli/serve.py`. Le bouton Quitter reste au web : il arrête le serveur.
3. **Vues de l'index** : `queries.py` vers `db/`, `explorer.py` et `summaries.py` vers `app/`, la logique d'écran des pages (titre d'une analyse, bilan, regroupement de Ranger, projets, recherche) aussi ; les formats français dans un seul module. **Fait le 2026-12-22** (D-075) : `db/nodes.py`, `app/formats.py`, `app/views.py`, `app/organize.py`, `folder_view` dans `app/explorer.py` ; `web/pages.py` passe de 873 à 549 lignes, faites de lecture d'adresse et de rendu. La vue de Ranger lit encore ses ajustements au format de l'adresse : ce sera l'étape 4.
4. **Ranger** : `Adjustments` construit directement ; la lecture du format des formulaires reste dans le web. Découpage de `organize/plan.py`. **Fait le 2026-12-22** (D-075) : `organize/categories.py`, `dates.py`, `adjustments.py` (vérifiés à leur construction), `plan.py` réduit au planificateur ; `web/organize_query.py` lit l'adresse.
5. `test_architecture.py` : `app` ne dépend jamais de `web` ni de Qt ; `web` devient une mince enveloppe. **Fait le 2026-12-22** (D-075) : `app/tasks.py`, `app/previews.py`, `app/exports.py` ; `test_architecture.py` interdit à `app/` FastAPI, Starlette, Jinja2, pydantic et Qt, et toute adresse de page sous les interfaces.

#### Bilan de la phase A (2026-12-22)

- **Ce qui a bougé** : `web/` passe de 3 089 lignes à 1 654, faites de lecture d'adresses et de formulaires, de rendu et de sécurité HTTP. La nouvelle couche `app/` (environ 2 500 lignes) donne tout ce qu'un écran montre ou fait, en objets Python simples : session, tâches, vues, commandes proposées, aperçus, exports, formats français, quatre erreurs écrites pour l'utilisateur. `organize/plan.py` est découpé ; les ajustements de Ranger se vérifient eux-mêmes.
- **Ce qui n'a pas bougé** : rien de ce que voit l'utilisateur. À chaque étape, toutes les pages et réponses d'un dossier de test ont été comparées avant et après (jusqu'à 161, y compris les erreurs et les exports) : identiques. La suite passe de 1 301 à 1 347 tests, dont 19 qui appellent `app/` sans serveur, et 9 qui vérifient les ajustements construits directement. `shellcmd`, le bac à sable et les lecteurs sûrs n'ont pas changé.
- **Ce qui reste au web, volontairement** : les signatures d'images calculées par le navigateur (D-069), la lecture des adresses (`organize_query.py`, `search_form.py`), le JSON des tâches pour la page de suivi (`jobview.py`), le bouton Quitter.
- **Ce que la fenêtre devra faire elle-même** : appeler `app/` (dans le processus moteur, phase B), montrer les textes en `Qt.PlainText`, enregistrer les exports (décision de la phase B).
- **Pas encore vérifié** : une sonde du bac à sable et un essai de l'AppImage après ces changements (aucun ne touche au bac à sable ; à faire avant toute nouvelle rc).

### B. Décisions à écrire avant la première ligne de Qt (abandonné, D-076)

- Deux processus par `fork` (règle 2), échanges par `socketpair` (format des messages, progression, annulation), moteur enfermé **sans réseau**.
- Décodage des images dans un processus à part (D-069).
- Où l'application enregistre un export ou un script de Ranger (règles 1 et 12).
- Sort du mode Docker (une fenêtre depuis un conteneur demande le socket d'affichage).
- PySide6 dans `DEPENDENCIES.md` (licence LGPL, poids de l'AppImage), et ce qui part : FastAPI, Uvicorn, Jinja2, `gateway.py`.
- Textes en `Qt.PlainText` partout, vérifié par un test.

### C. Prototype (abandonné, D-076)

Fork, moteur enfermé, petite fenêtre qui liste les analyses et en lance une avec sa progression ; sonde du bac à sable sur l'hôte ; poids de l'AppImage mesuré. Puis les écrans un par un ; l'interface web retirée à la fin (elle reste sur `archive/web-v1`).
