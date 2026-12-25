# Feuille de route

Chaque phase est validée (tests réellement exécutés, documentation à jour) avant de passer à la suivante. Le moteur est construit et vérifié en ligne de commande avant l'interface web.

## Phase 0 — Cadrage
- [x] Lire et consolider les documents de départ.
- [x] Choisir la version Python (D-017).
- [x] Définir les montages en lecture seule et la sélection des racines (D-008 à D-011).
- [x] Définir les statuts de scan (D-012).
- [x] Trancher les règles de parcours, tailles et doublons (D-013 à D-015).
- [x] Validation de ces documents par le mainteneur.

## Phase 1 — Socle et confinement
Aucun parcours de fichiers dans cette phase.

- [x] Paquet `treeaudit` (disposition `src/`), `pyproject.toml`, `uv.lock`.
- [x] Images Docker `dev` et `app` (D-019), `Makefile`.
- [x] Configuration TOML, erreurs typées, journalisation.
- [x] Module `roots` : validation des racines et détection du volume système (D-009).
- [x] CLI : `treeaudit roots check <chemin>` et `treeaudit roots list`.
- [x] API minimale : `GET /health`, `GET /api/roots` ; contrôle de `Host` ; en-têtes de sécurité.
- [x] Dockerfile et `compose.yaml` durcis, `compose.selinux.yaml`.
- [x] pytest, ruff, mypy.

**Critères d'acceptation**
1. `make test`, `make lint` (`ruff check`, `ruff format --check`) et `make typecheck` (`mypy`) passent dans le conteneur `dev`, sorties montrées. Aucune installation sur l'hôte.
2. `treeaudit roots check` accepte un dossier valide et refuse chaque cas de D-009 avec un message clair et un code de sortie non nul.
3. L'application refuse de démarrer si le dossier de données est dans une racine, ou une racine dans le dossier de données.
4. `GET /api/roots` renvoie identifiants et libellés, sans chemin hôte.
5. `docker compose up` démarre un conteneur non-root, cible en `:ro`, système de fichiers racine en lecture seule, sans capacités, port publié sur `127.0.0.1` seulement ; vérification manuelle documentée sous Mint et sous Fedora/Nobara.
6. La documentation d'installation (natif et Docker) suffit pour lancer le projet sur une machine vierge.

**Tests de sécurité de la phase**
- Refus de : `/`, `/home`, `/etc`, `/proc`, `/proc/1`, `/sys/kernel`, `/dev`, `/run`, dossier personnel entier, chemin relatif, chemin avec `..`, chemin inexistant, fichier, lien symbolique vers un dossier valide.
- Refus du volume système sans `allow_system_volume`, acceptation avec ; détection testée sur des exemples de `mountinfo` (ext4, btrfs avec sous-volumes, montage bind, overlay).
- Racine contenant ou contenue dans le dossier de données refusée.
- API : identifiant de racine inconnu ou ressemblant à un chemin (`../etc`, `%2Fetc`, `/etc`) → 404 ou 422, sans chemin dans la réponse.
- API : `Host: evil.example` → 400 ; aucune réponse ne contient `Access-Control-Allow-Origin`.
- Test statique (AST) : aucun `subprocess`, `os.system`, `os.popen`, `shutil.rmtree`, `os.remove`, `os.unlink`, `os.rename`, `Path.unlink`, `Path.write_*`… dans `src/` ; écritures de fichiers autorisées uniquement dans `db` et `reports`.
- Test du fichier Compose (analyse YAML) : ports préfixés par `127.0.0.1:`, cibles en `:ro`, pas de `privileged`, pas de `docker.sock`, pas de `:z`/`:Z`, présence de `cap_drop: [ALL]`, `read_only: true`, `user`, `no-new-privileges`.
- Manuel (documenté, hors CI) : `touch` dans la cible depuis le conteneur échoue avec « Read-only file system ».

## Phase 1 bis — Confinement réseau (D-020)
- [x] Service `gateway` (relais TCP stdlib, sans montage de données).
- [x] `app` sur un réseau interne sans sortie.
- [x] Tests : `app` ne joint pas Internet ; l'API reste joignable via `127.0.0.1` ; `gateway` n'a aucun volume ; analyse du fichier Compose.

## Phase 2 — Inventaire
- [x] Parcours itératif par descripteurs (`O_NOFOLLOW`), profondeur maximale.
- [x] Analyse d'un sous-dossier de la racine (`--path`, D-021).
- [x] Métadonnées, tailles logique et allouée, liens physiques comptés une fois.
- [x] Noms en octets, forme affichable.
- [x] Erreurs et exclusions enregistrées ; statuts D-012.
- [x] Annulation et progression.
- [x] Index SQLite par lots.
- [x] CLI : `treeaudit scan <id-racine>`, `treeaudit scan show <id-scan>`.
- [x] Mesure de performance (2026-10-20), sur l'arborescence synthétique `tools/make_dummy_tree.py` (152 246 entrées dont 149 942 fichiers, 2 298 dossiers, 11 Mo réels) :
  - Docker : 2,7 s, 27 Mio de mémoire maximale, statut `complete` ;
  - natif (Python 3.14 de l'hôte) : 2,1 s, 35 Mio ;
  - base SQLite : environ 42 Mo, soit environ 270 octets par entrée.
  Le mainteneur mesure lui-même sur ses données réelles (aucune donnée personnelle n'est transmise).

## Phase 3 — Dossiers parasites (D-023, D-025)
- [x] Catalogue de règles versionné (`src/treeaudit/parasites/rules.toml`, 41 règles, 45 depuis D-053) : Python, JavaScript, JVM, Rust, .NET, PHP, Dart, Elixir, Haskell, CMake, Terraform, restes macOS / Windows / Linux, verrous et sauvegardes d'éditeurs, fichiers auxiliaires LaTeX, bibliothèques recopiées.
- [x] Indices et contre-indices (ex. `pyvenv.cfg`, `package.json` ou `.csproj` à côté, fichier étranger dans un `__pycache__`), analyse sur l'index uniquement.
- [x] Indicateur de confiance en pourcentage (vert ≥ 80, orange ≥ 50, rouge en dessous ; seuil d'affichage 30 %) avec l'explication des indices.
- [x] Commande de recréation affichée ; corbeille, suppression et archivage proposés, **jamais exécutés**.
- [x] Sélection de plusieurs détections (numéros, intervalles, `green`) et commande unique sur plusieurs lignes (`\`), chemins échappés.
- [x] Chemin hôte affiché en Docker (`TREEAUDIT_DISPLAY_PATH_<ID>`, affichage uniquement).
- [x] Tests de faux positifs (`venv` sans `pyvenv.cfg`, `bin` de scripts personnels, lien symbolique nommé `node_modules`) et de noms hostiles dans les commandes.

## Phase 4 — Doublons exacts (D-015, D-026)
- [x] Regroupement par taille (index seul), empreinte partielle (premiers et derniers 64 Kio), SHA-256 complet.
- [x] Lecture sûre : chaque dossier ouvert depuis la racine avec `O_NOFOLLOW`, fichier ouvert avec `O_NONBLOCK`, identité (inode, taille, date) vérifiée avant et après lecture ; fichiers modifiés ou remplacés exclus et signalés.
- [x] Liens physiques distingués des doublons.
- [x] Comparaison octet à octet optionnelle (`--verify-bytes`).
- [x] Micro-nettoyage (`--micro`) : fichiers de moins de 1 Kio et fichiers vides, regroupés par zone, jamais sélectionnés en masse.
- [x] Copies protégées : fichiers-marqueurs, dépôts git, logiciels et dépendances installés ; une copie hors logiciel toujours gardée.
- [x] Copie à garder suggérée et expliquée ; commande unique (corbeille ou suppression) pour les autres copies.
- [x] Mesures (2026-10-20, arborescence synthétique de 152 970 entrées, Docker) : analyse principale 0,3 s (8,9 Mio lus) ; micro-nettoyage 0,16 s en natif après correction d'une requête SQL (2 s auparavant) ; affichage du micro-nettoyage 0,5 s et 32 Mio (159 Mio auparavant).
- [x] Rapport JSON et CSV : fait à la phase 6 (exports de l'analyse, des parasites et des doublons, dans « Détails techniques »).

## Phase 5 — Filtres (D-027)
- [x] Extension, nom exact, glob de nom, glob de chemin, regex sur le nom et sur le chemin relatif, type, taille.
- [x] Option de casse (Unicode) ; correspondance entière ou partielle pour les regex.
- [x] Aperçu : nombre de résultats, taille totale (liens physiques comptés une fois), exemples triés par taille, chemin ou date.
- [x] Protections ReDoS : longueur maximale, refus des motifs dangereux, budget de temps ; annulation.
- [x] Tests : casse, Unicode NFC/NFD, fichiers cachés, regex invalides et dangereuses, aucun résultat, regex compilée une seule fois, aucune écriture.
- [x] Mesures (Docker, 152 970 entrées) : 0,01 à 0,7 s selon le critère, 22 Mio.
- Aucune commande de suppression à partir d'un filtre (recherche seule).

## Phase 6 — Interface web et rapports (D-028)
- [x] Choix du sous-dossier dans la zone autorisée (sélecteur en direct, D-021).
- [x] Lancement, progression et annulation d'un scan ou d'une analyse de doublons.
- [x] Répartition de l'espace (exploration dossier par dossier, barres proportionnelles), extensions, erreurs, exclusions.
- [x] Dossiers parasites et doublons : sélection, copie à garder modifiable, commande générée à copier.
- [x] Recherche (formulaire, aperçu, export).
- [x] Exports JSON et CSV (scan, inventaire complet, parasites, doublons, recherche), formules neutralisées.
- [x] Tests : XSS par noms piégés sur chaque page (analyse HTML), absence de code en ligne, CSRF, sélecteur (`../`, chemins absolus, liens), en-tête `Host`, CSV piégés.
- [x] Mesures (Docker, 152 970 entrées) : pages de 0,01 à 0,6 s (1,3 s pour les parasites) ; inventaire CSV complet 0,57 s (25 s avant regroupement des lignes envoyées).
- [x] Vérification visuelle et au clavier dans un navigateur (2026-12-21, `tools/browser_checks/keyboard.cjs`, Chromium et Firefox, AppImage rc.5) : parcours au seul clavier (analyse, doublons, une case cochée par Espace, commande préparée, thème) ; sur 30 pages, chaque élément atteint par Tab, focus visible et dans la fenêtre, un nom pour chacun, lien « Aller au contenu » en premier, aucun `tabindex` positif ni piège ; captures du focus regardées en thème clair et sombre, sur ordinateur et téléphone. Le script trouve un contour retiré, un bouton sans nom, un `tabindex` positif et un piège. Non essayé : un lecteur d'écran.

## Phase 6 ter — Disques mécaniques et machines modestes (D-030)
- [x] Outil de mesure sans nom de fichier (`make bench`), type de disque détecté.
- [x] Arborescence synthétique d'un million d'éléments (`--scale 2.8 --heavy-mb 300`).
- [x] Analyse : métadonnées lues dans l'ordre des inodes.
- [x] Doublons : début / fin / complet, ordre physique (`FIEMAP`), `posix_fadvise`, un seul fil de lecture.
- [x] Empreintes réutilisées entre analyses (début, fin, complète).
- [x] Résumés du bilan mis en cache.
- [x] Base allégée (−24 %), cache SQLite et lots plus grands.
- [x] Résultats « à nettoyer » mis en cache (1,9 s → 0,003 s sur 1 000 000 d'éléments), numérotation identique au calcul direct (D-031).
- [x] Images en Python 3.14 (−2,5 % seulement : l'écart Docker / natif vient du conteneur, D-031).
- [ ] Plus tard, si utile : alléger le code Python de l'analyse (~20 % sur SSD, presque rien sur disque mécanique) ; ne plus stocker deux fois les chemins (base ~25 % plus petite).
- [x] Mesure sur un vrai disque 5 400 tours, à froid (2026-10-20) : disque USB 2,5 pouces ST1000LM025, ext4, dossier factice de 153 316 éléments et 527 Mo, cache du noyau vidé avant chaque mesure, une mesure par cas :
  - analyse : 8,0 s → **4,3 s (−46 %)** ;
  - doublons : 9,3 s → **7,0 s (−25 %)**, 338 → 307 Mio lus ;
  - deuxième recherche de doublons : **0,1 s, 0 octet lu** ;
  - mémoire maximale : 31 → 75 Mio (cache SQLite plus grand).
  Le dossier factice étant écrit d'un seul tenant, ses fichiers sont contigus : sur un disque de sauvegarde fragmenté, l'ordre physique devrait apporter davantage.

## Phase 7 bis — Mode natif sous bac à sable, vers une AppImage (D-038)
- [x] Prototype Landlock + seccomp, prouvé par des tests et sur l'hôte.
- [x] Étape 1 : bac à sable pour toutes les commandes natives, refus de démarrer s'il est incomplet, fichiers temporaires de SQLite dans un dossier privé.
- [x] Étape 2 : première AppImage, construite dans Docker ; zéro configuration ; bouton « Quitter » ; essai réel sur l'hôte.
- [x] Étape 3 : disques détectés à chaud (natif) ; le choix libre d'un dossier quelconque n'est pas fait (voir D-038).
- [x] Étape 4 : relecture de sécurité (deux contournements trouvés et fermés : SCTP/MPTCP, `chattr`), décision : AppImage recommandée, Docker pour les noyaux anciens et le développement.
- [x] Publier l'AppImage (fichier à télécharger) pour qu'elle devienne le démarrage par défaut (D-062) : construction et brouillon de Release par GitHub à chaque étiquette de version, README et guide qui commencent par « Télécharger », erreurs de démarrage notifiées sur le bureau. Première publication : `v1.0.0-rc.3`, le 2026-12-17 (pre-release, fichier public vérifié par son empreinte) ; les rc.1 et rc.2 sont restées en brouillon. Chaque version suit `RELEASE.md`.

## Phase 6 octies — Cet ordinateur (D-037)
- [x] Partitions de données du disque système proposées, jamais celles du système (vérifiées sur l'hôte et dans le conteneur).
- [x] Dossier personnel proposé en entier, en lecture seule, secrets jamais lus.
- [x] Dossier de TreeAudit écarté par identité de toute analyse, du sélecteur et des archives ; signalé dans l'explorateur et le panier.
- [x] Messages : disques trouvés au démarrage ; « branché et ouvert ».
- [x] Essai réel : `/mnt/Data` proposé comme partition interne, `data/` reconnu par identité ; dossier personnel monté en lecture seule, `.ssh` et `.mozilla` cachés.

## Documentation
- [x] Guide d'utilisation (`docs/guide/`) : onze chapitres, de l'installation au dépannage, vérifiés contre le code.
- [x] `ARCHITECTURE.md` remis à jour pour les développeurs : carte des modules, deux modes d'exécution, tâches de fond, chemin d'une commande, IA, modèle de données, pièges SQLite, recettes.

## Phase 11 — Projets et logiciels (D-044)
- [x] Détection sur l'index : projets par fichiers marqueurs ou dépôt git, logiciels et jeux (Steam, GOG, Wine, programmes Windows, `.app`, AppImage). Seul le dossier le plus haut est retenu, et rien n'est cherché dans les dépendances ni les dossiers cachés.
- [x] Taille, fichiers, dernière modification du contenu propre ; tri par taille ou par ancienneté.
- [x] Dossiers recréables de chaque projet : commande par le mécanisme du nettoyage, avec les mêmes numéros.
- [x] Essai réel : `big_dummy_folder` (un million d'entrées), détection en 1,9 s.

## Phase 10 — Ranger un dossier (D-041)
- [x] Étape A, sans IA : plan (projets et logiciels en bloc, dossiers homogènes gardés, fichiers en vrac par type et année), aperçu, script de rangement et script d'annulation, testés en les exécutant.
- [x] Ajustements dans l'aperçu : laisser en place, changer de catégorie, renommer les dossiers ; repris par les scripts.
- [x] Étape B : sous-dossiers suggérés par l'IA (mode expert), affichés seulement, appliqués par l'utilisateur ; banc d'essai (Ministral 98 %, piège sans effet).
- [x] Suggestions en tâche de fond, avec progression et annulation.
- [x] Sous-dossiers proposés par des règles fixes, pour tous, sans IA (D-050) : thèmes et mots communs, explicables, instantanés ; séries d'appareil photo écartées après un essai sur un vrai dossier.
- [x] Au-delà de 30 sous-dossiers : « Proposer la suite », lot par lot (D-054).
- [x] L'année d'une photo lue dans son nom quand une copie a changé sa date ; catégories dépliées gardées ; tableau lisible sur téléphone (D-056).
- [x] Ranger : marque « en double » quand les doublons sont connus, lignes regroupées par sous-dossier, case de sous-dossier plus large.
- [x] Photos sans nom parlant : regroupées par journée, date du nom ou de modification hors copie (D-057) ; 159 → 809 photos classées sur 1 330 du vrai dossier. Reste possible plus tard : la date EXIF (lire le contenu, décision à part).
- [ ] À réfléchir : les photos encore sans groupe (521 sur 1 330 du vrai dossier : journées de moins de cinq photos, dates de copie). Idée du mainteneur : les trier soi-même en les regardant, les nommer, et s'aider de Czkawka (images semblables).
- [x] Suggestions de l'IA retirées de Ranger (D-051), gardées sur la branche `legacy-ai-subfolders`.
- [x] Avis de l'IA dans « À nettoyer » mesuré contre les règles seules, puis mode expert retiré (D-052).

## Phase 9 bis — Mode expert, LLM local (D-040)
- [x] Étape 1 : conteneur llama.cpp (Vulkan) sans Internet, téléchargement vérifié des modèles, banc d'essai ; Ministral 3 3B retenu (16/16, aucune réponse dangereuse).
- [x] Second jeu de cas, jamais utilisé pour régler : 10/12, une réponse dangereuse (sauvegardes de jeu), d'où l'affichage asymétrique.
- [x] Étape 2 : « Avis de l'IA » sur les dossiers à vérifier, en tâche de fond ; alertes mises en avant, aucune case touchée.
- [x] Retiré (D-052) : une réponse dangereuse sur 14, et des alertes qui ne faisaient que confirmer le rouge des règles. Code gardé sur la branche `legacy-expert-mode`.
- [x] Règles : les quatre dossiers à nettoyer que la comparaison a montrés non listés sont détectés (D-053).

## Phase 6 septies — Explorateur et panier (D-036)
- [x] Explorateur : tri, pages, dates, repères (à nettoyer, en double, protégé).
- [x] Fiche d'un élément (autres copies, raison des repères).
- [x] Panier : sélection entre dossiers, commande construite par le serveur depuis l'index.
- [x] Essai réel sur `dummy_folder` : 30 000 éléments par dossier, 0,13 s par page.
- [x] Aperçu des images (D-046) : fiche et vue galerie, octets d'origine lus comme pour les doublons, type reconnu au contenu, SVG exclu.

## Phase 6 sexies — Sans make (D-035)
- [x] Lanceur `./treeaudit` (bash) à la place du `Makefile`, mêmes validations avant montage.
- [x] `.env` lu comme des données (jamais exécuté), testé ; SELinux détecté.

## Phase 6 quinquies — Tout par l'interface (D-034)
- [x] `make up` suffit : aucun fichier de configuration ; disques externes activés et archives dans `archives/` par défaut.
- [x] Page « Mes archives ».
- [x] `.env` documenté comme ancien mode expérimental, non testé.
- [x] Essai réel : `make up` sans aucun dossier configuré ; disque système refusé ; dossier d'archives créé et validé.

## Phase 6 quater — Disques externes (D-033)
- [x] Détection des disques montés sous `/run/media/<utilisateur>`, `/media/<utilisateur>`, `/media` et `/mnt`. Exclusion par disque physique via sysfs (partitions, LUKS, LVM, RAID), refus en cas de doute.
- [x] Docker : détection sur l'hôte, montage individuel en lecture seule récursive des seuls disques acceptés, nouvelle vérification dans le conteneur ; dossier de `.env` devenu facultatif.
- [x] Interface : choix d'un disque avec son occupation, et liste des disques non proposés avec la raison.
- [x] Essais réels : `/mnt/Data` (partition du NVMe système) refusé ; un disque forgé sur le NVMe système refusé dans le conteneur ; le mode « un dossier » est inchangé.
- [x] Essai avec un vrai disque USB (mainteneur) : détection et analyse réelles faites (2026-10-29) ; clé exFAT, NTFS et btrfs retirée pendant la recherche de doublons (2026-11-19, `TEST_PLAN.md`) ; disque USB virtuel débranché à chaud dans une machine virtuelle pendant la recherche de doublons et la lecture des dates (2026-12-17, D-074). Faits le 2026-12-22 avec une vraie clé : branchement après le démarrage en Docker (partie A du protocole) ; retrait à la main pendant la recherche de doublons en btrfs et en NTFS (ntfs-3g) : la rc.5 finissait encore « incomplète » en btrfs (clé restée montée « sans disque ») ; corrigé, les deux s'arrêtent net en « échec : dossier indisponible » (D-074).

## Phase 6 bis — Archivage vérifié (D-024)
- [x] Dossier de sortie dédié, déclaré et validé (D-032) : natif, hôte (`make check-root`) et conteneur.
- [x] Archive `.tar.gz` / `.tar.xz` (bibliothèque standard) écrite sous un nom temporaire, publiée sans jamais écraser, fichier temporaire retiré en cas d'échec ou d'annulation (`make archive`).
- [x] Vérification après écriture (type, nom, droits, taille et SHA-256 de chaque entrée, somme de contrôle gzip/xz) avant tout « feu vert ».
- [x] Espace disque vérifié avant de commencer ; liens archivés comme liens ; fichiers spéciaux signalés (archive `incomplete`).
- [x] Avertissement si l'archive est sur le même disque que l'original.
- [x] Mesures (SSD, 1 040 903 éléments, 1,3 Gio, Docker) : 97 s vérification comprise, moins de 55 Mio de mémoire (D-032). Extraction par GNU tar 1.35 identique à l'original (contenu, droits, dates, liens).
- [x] Interface web : bouton « Archiver » (choix du dossier et exploration de l'espace), confirmation, progression, annulation, résultat en clair. Essai réel par la passerelle Docker, annulation comprise.
- [x] Revue de sécurité dédiée (2026-10-21, `SECURITY.md`) : 3 défauts corrigés et testés, risques résiduels documentés.

## Phase 7 — Similarité (fichiers et arborescences)
- [x] Définir les critères d'identité (mêmes chemins relatifs, mêmes empreintes) (D-058).
- [x] Définir un score de similarité explicable : part de chaque côté retrouvée dans l'autre, octets et fichiers (D-058).
- [x] Tester arbres renommés, sous-ensembles et fichiers manquants (aussi modifiés, déplacés, liens physiques, petits fichiers, familles).
- [x] Distinguer faits et heuristiques dans l'affichage : suppositions à part, jamais comptées.
- [x] Photos ressemblantes (D-069) : le navigateur décode, TreeAudit calcule empreinte et vignette ; deux tests (empreinte, corrélation), copies identiques séparées des autres versions. Essayé sur 2 999 images réelles.
- [x] Comparer deux analyses, deux disques analysés séparément (D-079, 2026-12-23) : ce qui manque d'un côté ou diffère, par dossier, depuis l'index seul.

## Phase 8 — Validation Linux
- [ ] Tests complets sous Linux Mint et Fedora/Nobara. Nobara 44 (noyau 7.3) fait le 2026-11-09 : suite complète en Docker ; AppImage en natif (analyse, doublons, serveur sur 127.0.0.1 seulement, liens non suivis, sonde du bac à sable 34/34 sur l'hôte), refait le 2026-11-25 (37 essais, io_uring compris, tous conformes). Linux Mint 22.3 en machine virtuelle (noyau 7.0, Landlock ABI 8), 2026-11-23 : AppImage lancée par double-clic, sonde du bac à sable, analyses et doublons conformes à la fiche. Refait le 2026-12-17 avec les AppImage rc.3 (celle de GitHub, vérifiée par son empreinte) et rc.4 : index d'une version précédente mis à jour sans perte, analyse, doublons, archive vérifiée, dates de prise de vue, tour des pages dans Chromium et Firefox, « Quitter » sans processus restant ; disque USB virtuel débranché à chaud (D-074). Reste sur Mint : le mode Docker (la vraie clé a été essayée sur Nobara, 2026-12-22).
- [x] Volumes externes (ext4, btrfs, NTFS, exFAT), noms particuliers : clé USB formatée en exFAT, NTFS et btrfs le 2026-11-19 (`TEST_PLAN.md`), disque dur USB ext4 le 2026-11-24 ; analyses et doublons identiques à la fiche, débranchement pendant une lecture signalé. Depuis la rc.4 (D-074), un retrait pendant la recherche de doublons ou la lecture des dates l'arrête en « échec : dossier indisponible » (essayé en machine virtuelle sur ext4).
- [x] Revue de sécurité complète (2026-11-09, `SECURITY.md` « Revue V1 ») : 5 défauts corrigés et testés, risques résiduels documentés.
- [x] Documentation installation, désinstallation, emplacement et suppression de la base locale (guide 01, « Où sont tes données » et « Désinstaller »).
- [x] Prérequis vérifiés et expliqués, jamais installés : `./treeaudit requirements` (D-059).
- [x] Aucune anomalie critique connue avant de déclarer la V1 terminée. **V1 candidate le 2026-11-10** (D-061), **seconde candidate `1.0.0-rc.2` le 2026-11-25** (photos ressemblantes, catégories de Ranger, corrections de deux audits), **troisième `1.0.0-rc.3` le 2026-11-28** (dates de prise de vue des photos et vidéos, Graphismes, bibliothèques recopiées ; D-071 à D-073), **quatrième `1.0.0-rc.4` le 2026-12-17** (disque débranché pendant une lecture : arrêt net, D-074 ; essai sur Linux Mint 22.3 ; restée en brouillon), **cinquième `1.0.0-rc.5` le 2026-12-21** (la rc.4 et le bouton « Voir le résultat »), **sixième `1.0.0-rc.6` le 2026-12-22** (clé btrfs retirée : arrêt net, D-074 ; essais avec une vraie clé). Puis relecture complète de l'architecture (couche `app/`, D-075) et abandon de l'application de bureau (D-076) ; **1.0.0 publiée le 2026-12-22** depuis `main` (fichier public vérifié par son empreinte), sans changement visible depuis la rc.6 : **V1 terminée** ; **1.1.0 publiée le 2026-12-23** (fichier public vérifié par son empreinte) (visionneuse de texte D-078, accès réservé au compte qui a lancé TreeAudit D-077 ; essais dans des VM Linux Mint 22.3 et Mint 27 avec un vrai second compte) : aucune anomalie critique connue. Essai restant, facultatif : le mode Docker sur Mint. Déjà faits : session Wayland de Cinnamon dans Linux Mint 27 (2026-12-23 : le double-clic ouvre Firefox sur TreeAudit, la notification d'erreur s'affiche, le contrôle du compte accepte Firefox), navigateur au clavier (2026-12-21), branchement après le démarrage en Docker et vraie clé retirée en btrfs et NTFS (2026-12-22), Linux Mint (AppImage), clés NTFS, exFAT et btrfs, disque arraché.

## Phase 9 — IA locale (optionnelle)
**Abandonnée** (D-052, 2026-11-02) : mesurée, l'IA locale n'apportait rien que les règles ne fassent mieux, et une IA en ligne enverrait les noms de fichiers à l'extérieur. Lignes gardées pour l'historique, barrées : elles ne seront pas faites. Le code est sur la branche `legacy-expert-mode`.

- ~~Cas visés : trancher les détections ambiguës (bibliothèque recopiée ou modifiée, dossier `bin` incertain…) et expliquer les résultats.~~
- ~~Comparer runtimes et modèles par benchmark ; documenter taille, RAM et performances.~~
- ~~N'envoyer que les métadonnées nécessaires.~~
- ~~Le modèle propose, il n'exécute jamais rien (CLAUDE.md, règle 8).~~
- ~~Tester les réponses erronées.~~
- ~~Vérifier que le produit fonctionne sans IA.~~

## Après la V1
- [x] Visionneuse texte en lecture seule, avec taille limitée (D-078, 2026-12-22) : début du fichier (64 Kio), binaire refusé, avertissement pour les noms de secrets ; d'abord, le serveur ne répond plus qu'au compte qui l'a lancé (D-077).
- [x] Comparer deux analyses (D-079, 2026-12-23), voir la phase 7.
- Suggestions d'archivage ou de compression.
- Propositions de rangement à examiner (sans exécution).
- Éventuelle quarantaine réversible, après spécification et revue de sécurité séparées.
- **Outil pour agents IA (serveur MCP), reporté** (2026-11-18). L'idée : un serveur sur l'entrée et la sortie standard, sans port réseau, qui donnerait à un agent les faits de l'index (recherche, doublons, place prise, dossiers recréables). Il ne donnerait jamais de commande de nettoyage, et les noms de fichiers y seraient marqués comme de simples données. Il serait pour le seul mainteneur, pas une brique pour d'autres développeurs. Il ne sera rouvert, par une décision écrite, qu'à l'une de ces conditions :
  - un modèle local bat les règles sur les cas de D-052, sur une machine ordinaire ;
  - le mainteneur accepte explicitement que les noms partent chez un fournisseur en ligne, ce qui reviendrait sur D-052.

## V2 — Plus tard
- [ ] Évaluer Windows après stabilisation Linux.
- [ ] Ajouter protections et tests Windows avant d'annoncer le support.
