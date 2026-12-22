# Application de bureau : conception (phase B, proposition)

État : **abandonné** (2026-12-22, D-076). Le mainteneur a renoncé à l'application de bureau ; la version web reste l'interface de TreeAudit. Ce document est gardé comme trace des raisons. Rien n'en a été appliqué.

Proposition d'origine : une fois validé, chaque point devait devenir une entrée datée de [DECISIONS.md](DECISIONS.md), puis le prototype (phase C) le vérifier. Il fait suite à la [relecture de l'architecture](REVUE_ARCHITECTURE.md), dont la phase A a préparé le terrain : tout ce qu'un écran montre ou fait est dans `app/`, sans HTTP ni fenêtre (D-075).

## Ce qui ne change pas

Les règles de `CLAUDE.md` restent entières. En particulier :

- **rien n'écrit sur ce qui est audité** : TreeAudit propose des commandes et des scripts, l'utilisateur les lance (D-024, D-025) ;
- **aucun programme lancé** : ni `subprocess`, ni `exec` (règle 2) ; d'où `fork` plus bas ;
- **le noyau enferme chaque processus** (Landlock et seccomp, D-038), avec la sonde sur l'hôte à chaque changement (règle 17) ;
- les noms de fichiers sont des **données hostiles**.

Ce qui change : la fenêtre remplace le navigateur. Il n'y a plus de serveur, plus de port, plus de page.

## Trois sortes de processus

```mermaid
flowchart LR
    F[Fenêtre<br/>Qt, textes simples] <-->|socketpair| M[Moteur<br/>app/, index, disques]
    M <-->|socketpair| Z[Décodeur<br/>aucun fichier, aucun réseau]
    M --- I[(index)]
    M --- D[(disques audités,<br/>lecture seule)]
```

| | Fenêtre | Moteur | Décodeur d'images |
|---|---|---|---|
| Rôle | afficher, envoyer les demandes | tout `app/` : session, tâches, vues, commandes, exports | transformer des octets d'image en pixels réduits et en signature |
| Lit les disques audités | **non** | oui (lecteurs sûrs, `O_NOFOLLOW`) | **non**, rien du tout |
| Lit l'index | **non** | oui | non |
| Écrit | réglages de Qt seulement (à mesurer) | index, archives, exports | **rien** |
| Réseau | aucun TCP | **aucun socket** | **aucun socket** |
| Code de Qt chargé | oui (widgets) | **non** | oui (lecture d'images seulement) |

### Démarrage, dans cet ordre

1. Le lanceur (`entry.py`) lit la configuration et prépare le dossier de données, comme aujourd'hui.
2. Il crée les paires de sockets (`socket.socketpair`), **avant tout fil d'exécution et avant d'importer Qt**. Un `fork` après le démarrage de Qt copierait un état à moitié fait (fils, verrous).
3. `fork` du **moteur** : il ferme ce qui ne le concerne pas, entre dans le bac à sable, puis attend les demandes.
4. `fork` du **décodeur** :
   - il importe le seul module d'images de Qt (`QtGui`) ;
   - il charge les greffons d'images (JPEG, PNG, WebP, GIF, TIFF, BMP) en décodant une petite image de chaque format, car un greffon chargé plus tard demanderait de lire un fichier ;
   - puis il s'enferme sans aucun accès aux fichiers.
5. Le lanceur **devient la fenêtre** : il s'enferme à son tour, puis crée `QApplication`.

`fork` n'est pas `exec` : aucun programme n'est lancé, la règle 2 tient. Le test statique qui interdit `subprocess` et `os.system` reste en place ; un nouveau test vérifie que `os.fork` n'est appelé que dans le module de démarrage.

### Fin

- **Fermer la fenêtre** envoie « quitter » au moteur. Il annule la tâche en cours : une archive à moitié écrite est supprimée, comme aujourd'hui avec le bouton Quitter. Puis il s'arrête.
- **La fenêtre disparaît** (plantage) : le moteur voit la fin du socket et fait de même.
- **Le moteur disparaît** : la fenêtre le dit en clair et propose de quitter. Elle ne relance rien seule.
- **Un décodeur disparaît** : le moteur note l'image « indécodable » et en demande un autre (voir plus bas).

## Les échanges

- `socketpair(AF_UNIX, SOCK_SEQPACKET)` : les messages arrivent entiers, dans l'ordre, sans adresse ni nom dans le système de fichiers.
- **Format** :
  - du JSON en UTF-8, avec une taille maximale par message, par exemple 16 Mio ;
  - **jamais `pickle`**, car relire un pickle peut exécuter du code ;
  - le moteur vérifie chaque demande comme le serveur vérifiait chaque requête : il ne fait pas confiance à la fenêtre.
- **Demandes nommées dans une table écrite à la main** : « vue accueil » → `views.home`, « commande panier » → `commands.basket_command`… La table ne passe jamais par `getattr` sur un nom reçu. Une demande inconnue est refusée.
- **Réponses** :
  - les objets de `app/`, convertis en données simples par un seul module (`app/wire.py`, à écrire) ;
  - les chemins y sont toujours des **textes d'affichage** (`rel_path_display`, déjà rendus visibles par `visible()`), jamais les octets bruts ;
  - un test vérifie que chaque vue se convertit et qu'aucun octet brut n'en sort.
- **Erreurs** : les quatre de `app/errors.py`, avec leur texte écrit pour l'utilisateur.
- **Tâches** :
  - le moteur envoie la progression d'une tâche de lui-même, quelques fois par seconde au plus ;
  - « annuler » est une demande comme une autre.
- **Gros résultats découpés en pages** : un plan de Ranger peut compter 300 000 déplacements. La page web n'en montrait que 30 par catégorie, sauf avec « tout voir » ; la fenêtre demandera la suite au besoin.
- Les commandes et les scripts proposés sont du texte, montré tel quel et copié à la demande. Où ils s'enregistrent est la question 1 plus bas.

## Le bac à sable de chaque processus (règle 17)

### Moteur

C'est le bac à sable actuel, **en plus strict** : il n'écoute plus aucun port, donc le filtre seccomp peut refuser `socket()` en entier, y compris TCP. Il garde la lecture partout où l'utilisateur peut lire, l'écriture limitée aux dossiers de données, d'archives et d'exports, aucune exécution, aucun signal aux autres.

### Décodeur

Le plus fermé des trois :
- Landlock sans **aucune** règle : ni lecture, ni écriture, ni exécution ;
- aucun socket ;
- signaux limités à son domaine ;
- il ne fait que lire des octets sur son socket et y écrire des pixels.

Une faille dans un décodeur d'image ne donnerait accès ni aux fichiers, ni au réseau, ni à l'index. Elle permettrait seulement de renvoyer une fausse signature, que le moteur traite comme aujourd'hui une signature envoyée par une page : vérifiée, jamais crue sur un chemin.

Bornes :
- taille d'entrée : celle de l'aperçu, `MAX_PREVIEW_SIZE` ;
- mémoire de décodage : `QImageReader.setAllocationLimit` ;
- délai : passé quelques secondes, l'ouvrier est arrêté.

Le premier décodeur sert de **modèle** : il crée par `fork` des ouvriers jetables, qui héritent de son enfermement. Un ouvrier bloqué ou mort est remplacé sans relancer l'application.

### Fenêtre

C'est le point délicat. Une fenêtre doit parler au serveur d'affichage (Wayland ou X11), souvent au bus de session D-Bus (accessibilité, thème), et lire polices, thèmes et bibliothèques. On ne peut donc pas lui couper les sockets Unix.

Proposition :
- **aucune lecture des disques audités ni de l'index**. Landlock n'autoriserait que les dossiers du système, de l'AppImage, des polices et des réglages ; la liste exacte est à mesurer au prototype, sur Fedora et sur Mint ;
- aucun TCP ;
- aucune exécution ;
- écriture limitée au cache de Qt et des polices ;
- surtout, **rien de dangereux à traiter** :
  - pas de HTML : textes en `Qt.PlainText`, voir plus bas ;
  - pas de décodage d'image : la fenêtre reçoit des pixels déjà décodés et les affiche tels quels (`QImage` construite sur un tableau d'octets, sans format à reconnaître) ;
  - pas de fichier ouvert.

Limite assumée : une fenêtre détournée garderait le bus D-Bus. Par les « portails » du bureau, elle pourrait par exemple demander l'ouverture d'une adresse dans le navigateur. Le navigateur d'aujourd'hui enfermait mieux ses onglets. La parade est de ne laisser arriver à la fenêtre que des textes simples et des pixels. Ce risque sera écrit dans `SECURITY.md`.

### Changements dans `core/sandbox.py`

- `Policy` gagne :
  - des dossiers de **lecture** (aujourd'hui, la lecture est permise partout) ;
  - un choix de sockets : aucun, Unix seulement pour la fenêtre, TCP pour l'ancien serveur.
- La sonde (`tests/security/test_sandbox.py`) teste les trois profils, sur l'hôte comme dans le conteneur, avant toute rc.

## Les images ressemblantes (révision de D-069)

D-069 avait confié le décodage au navigateur : ses décodeurs sont les plus surveillés, et son bac à sable les enferme. Sans navigateur, la proposition est :

- **les décodeurs de Qt** (fournis avec PySide6), dans le processus décodeur ci-dessus. Aucune nouvelle dépendance. Pillow reste écarté pour les raisons de D-069, notamment le format EPS qui lance Ghostscript ;
- l'orientation EXIF est appliquée (`setAutoTransform`), et la conversion de couleurs ne l'est pas, comme dans la page ;
- **la réduction et la signature sont recalculées par TreeAudit lui-même**, en Python, avec les mêmes formules que `similar_images.js` : gris sur 17 × 16 pour l'empreinte de 256 bits, vignette de 32 × 32. Les deux nombres ne dépendent donc pas de Qt au-delà du décodage ;
- une **nouvelle version de signature** (`images_db.ALGO`) : les signatures du navigateur restent en base, mais ne se mélangent pas aux nouvelles. Chaque image est recalculée une fois ;
- **à vérifier au prototype avant de décider** :
  - écart entre les signatures de Qt et celles du navigateur, sur les 182 images de test de D-069 ;
  - les seuils de 30 bits et de 0,95 de corrélation tiennent-ils ? ;
  - vitesse par rapport aux 80 à 140 ms par photo de 12 mégapixels mesurés dans le navigateur.

Mise à jour : les décodeurs suivent les versions de PySide6, moins vite qu'un navigateur. L'enfermement complet du décodeur compense.

## Textes affichés

- Tout texte venant d'un disque est affiché en `Qt.PlainText`. Jamais `setHtml`, `QTextBrowser` ni texte riche détecté automatiquement : un `QLabel` devine sinon le HTML dans un nom comme `<b>x</b>.jpg`.
- Deux tests :
  - un test statique interdit `setHtml`, `Qt.RichText`, `Qt.AutoText` et `QTextBrowser` dans le code ;
  - un test des écrans vérifie que chaque `QLabel` créé est en texte simple.
- Les noms passent par `visible()`, comme dans les pages : un saut de ligne dans un nom se voit, il ne fait pas une ligne de plus.
- **Pas de QtWebEngine** : ce serait un Chromium embarqué, lourd, qui ramènerait le HTML.

## Ce qui part, ce qui reste

- **Part, à la fin du portage** :
  - `web/` et ses gabarits, `static/app.js`, `similar_images.js` ;
  - `gateway.py` ;
  - FastAPI, Uvicorn, Jinja2, Starlette, et httpx (utilisé par les tests web) ;
  - pydantic, s'il ne sert plus qu'aux formulaires web ;
  - la vérification au clavier par Playwright, remplacée par l'équivalent dans Qt ;
  - la version web reste sur `archive/web-v1`.
- **Reste** : le moteur, `app/`, la ligne de commande, le bac à sable, l'AppImage.
- **Arrive** :
  - PySide6, et seulement ses modules utiles : `QtCore`, `QtGui` et `QtWidgets` ; ni QML, ni WebEngine, ni Multimedia ;
  - sa justification dans `DEPENDENCIES.md`.

### PySide6 en chiffres (PyPI, 2026-12-22)

- Version 6.12.1, licence **LGPL-3.0** (ou GPL). La LGPL est respectée sans effort : les bibliothèques de Qt restent des fichiers séparés que l'utilisateur peut remplacer en extrayant l'AppImage. Il faut joindre la licence et le dire.
- Paquet `PySide6-Essentials` pour x86_64 : **85 Mo compressés** (plus `shiboken6`, 0,3 Mo). L'AppImage actuelle pèse **34,5 Mo** : sans tri, elle passerait autour de 120 Mo. Retirer les modules inutiles devrait en enlever une bonne partie ; le prototype mesure.
- Il exige **glibc 2.34 ou plus**.
  - Fonctionnent : Ubuntu 22.04 et 24.04, Mint 21 et 22, Fedora récentes.
  - Ne fonctionnent plus : Ubuntu 20.04 et Debian 11.
  - Le guide d'installation le dira.
- Bibliothèques de l'hôte encore nécessaires à vérifier dans la machine virtuelle Mint : OpenGL/EGL, `xkbcommon`, `fontconfig`, `xcb-cursor` pour X11.

## Questions pour toi

Ces quatre points changent ce que voit ou installe l'utilisateur : à toi de trancher. Pour chacun, ma recommandation vient en premier.

1. **Où s'enregistrent les exports et les scripts de Ranger ?** Aujourd'hui, c'est le navigateur qui enregistre le téléchargement. Une fenêtre doit écrire le fichier elle-même, et la règle 12 n'autorise que le dossier de données et celui des archives.
   - **(a) Recommandé** : un **dossier d'exports** déclaré, par défaut `~/TreeAudit` ou un dossier choisi au premier export. Il serait validé comme le dossier d'archives : jamais dans une racine déclarée, écarté des analyses par son identité. Le moteur y écrit, jamais ailleurs. La règle 12 est étendue par une décision.
   - (b) Dans le dossier d'archives, sous `exports/` : rien de nouveau dans les règles, mais il faut que l'archivage soit configuré.
   - (c) Aucun fichier : copier le texte (commande, script, CSV) dans le presse-papiers et laisser l'utilisateur le coller où il veut. C'est le plus sûr, mais peu pratique pour un CSV de 100 000 lignes.
2. **Que devient le mode Docker ?** Une fenêtre lancée depuis un conteneur demande d'y monter le socket d'affichage de l'hôte, ce que la règle 3 refuse.
   - **(a) Recommandé** : l'application de bureau est **native seulement** (AppImage), puisque chaque protection existe déjà en natif (D-007, D-038). Le mode Docker reste avec la version web, sur `archive/web-v1`.
   - (b) Garder un mode Docker en ligne de commande seulement, sans interface.
3. **Publier une version web 1.0.0** depuis `archive/web-v1` avant le portage ?
   - **(a) Recommandé** : oui, la rc.6 promue en 1.0.0 sans changement de code, pour avoir une version stable pendant le portage. Après une ultime passe de vérifications (sonde, essai réel), et seulement avec ton accord pour l'étiquette.
   - (b) Non : la prochaine version publiée sera l'application de bureau.
4. **PySide6 comme dépendance** : une AppImage autour de 120 Mo avant tri, glibc 2.34 minimum, licence LGPL. D'accord pour l'ajouter au prototype ? Il serait installé dans le conteneur de développement et dans l'AppImage, **jamais sur ta machine**.

## Le prototype (phase C)

Une petite fenêtre :
- elle liste les analyses et en lance une, avec sa progression et l'annulation ;
- elle montre une image de test décodée par le décodeur enfermé.

Ce qu'il doit mesurer ou prouver avant d'aller plus loin :

- les trois processus démarrent, s'arrêtent proprement dans tous les cas de fin ci-dessus, et rien ne reste derrière : ni processus, ni montage ;
- la **sonde du bac à sable passe sur l'hôte** pour les trois profils : le moteur ne crée aucun socket, le décodeur n'ouvre aucun fichier, la fenêtre ne lit ni l'index ni un dossier audité ;
- la liste des lectures dont la fenêtre a besoin, sur Fedora (Wayland) et sur Mint (X11), dans la machine virtuelle ;
- l'écart des signatures d'images entre Qt et le navigateur, et la vitesse ;
- le poids de l'AppImage après tri des modules, et le temps de démarrage.
