# 14. Comparer deux analyses

Tu as copié ton dossier Photos sur un disque de sauvegarde, et tu veux savoir **s'il ne manque rien**. Ou tu as deux vieux disques et tu te demandes ce que l'un a de plus que l'autre. La page **⚖️ Comparer deux analyses** répond, dossier par dossier.

## 1. Analyser les deux côtés

Il faut une analyse de chaque côté, terminée. Par exemple :

- une analyse de `Photos`, sur ton disque habituel ;
- une analyse de la sauvegarde, sur le disque externe : le disque entier, ou seulement son dossier `Photos`.

Le bouton **« ⚖️ Comparer deux analyses »** apparaît sur l'accueil, sous « Mes analyses », dès qu'il y en a deux. Le bilan d'une analyse propose aussi **« ⚖️ Comparer avec une autre analyse »**, qui la choisit d'office comme A.

## 2. Choisir A et B

- **A, la référence** : le dossier d'origine.
- **B, comparée à A** : la sauvegarde.

Les fichiers sont associés par leur **chemin à partir du dossier analysé**. Par exemple, `2024/vacances.jpg` dans A est associé à `2024/vacances.jpg` dans B, même si les deux dossiers ne portent pas le même nom. Choisis donc des dossiers de départ qui se correspondent. Comparer `Photos` à un disque entier où les photos sont rangées dans `Sauvegarde/Photos` ne trouverait aucune correspondance : analyse plutôt le dossier `Sauvegarde/Photos` du disque.

Le bouton **« ⇄ Inverser A et B »** échange les deux côtés.

## 3. Lire le bilan

| État | Ce que ça veut dire |
|---|---|
| **Seulement dans A** | absents de B : à copier si B est ta sauvegarde |
| **Seulement dans B** | absents de A : ajoutés dans B, ou effacés de A depuis la copie |
| **Probablement déplacés** | pas au même endroit dans B, mais B a, dans un autre dossier, un fichier de même nom, même taille et même date : sans doute le même, rangé ailleurs |
| **Taille différente** | le même nom, mais pas le même contenu |
| **Même taille, date différente** | probablement identiques : la copie n'a pas gardé les dates, ou le fichier a changé sans changer de taille |
| **Identiques** | même taille et même date |

Clique sur un état : la page montre les **dossiers** qui contiennent de tels fichiers, les plus lourds d'abord. Clique sur un dossier pour voir ses **fichiers**, avec leur taille et leur date de chaque côté. Le nom d'un fichier mène à sa fiche dans l'analyse. Pour un fichier probablement déplacé, la ligne dit aussi où B le range.

**« ⬇️ Tout exporter (CSV) »** donne la liste complète, un chemin par ligne, avec son état, à ouvrir dans un tableur.

## Ce qu'il faut savoir

- **Rien n'est relu sur les disques.** TreeAudit compare les noms, tailles et dates enregistrés par les deux analyses. « Identiques » veut dire « même taille et même date », pas « contenu vérifié octet par octet ». Si l'un des disques a changé depuis son analyse, relance-la avant de comparer.
- **Dates à 2 secondes près.** Les clés USB et disques formatés en FAT ou exFAT arrondissent les dates à 2 secondes : un écart plus petit compte comme la même date.
- **« Probablement déplacés » est une supposition.** Deux fichiers différents peuvent avoir le même nom, la même taille et la même date (rare, mais possible). Un fichier qui a plusieurs copies dans A et une seule dans B n'est associé qu'une fois.
- **Un fichier renommé apparaît deux fois** : seulement dans A (l'ancien nom) et seulement dans B (le nouveau). Pour retrouver les copies où qu'elles soient, utilise les [doublons](04-doublons.md) sur une analyse qui contient les deux côtés.
- **Les majuscules comptent** : `Photo.JPG` et `photo.jpg` sont deux fichiers différents, comme sous Linux.
- **Seuls les fichiers sont comparés** : un dossier vide, un lien ou un fichier spécial ne l'est pas.
- **Comparaison partielle** : si l'une des analyses est incomplète, ou a des éléments illisibles ou exclus, la page t'avertit. Des fichiers peuvent alors apparaître à tort comme absents d'un côté.
- **La première comparaison de deux grosses analyses prend quelques secondes** (environ 5 secondes pour un million de fichiers de chaque côté, jusqu'à 15 secondes si presque tout a été rangé ailleurs) ; ensuite, elle est gardée et s'affiche tout de suite. Elle est effacée si tu « oublies » l'une des deux analyses.
- **Aucune commande n'est proposée.** Pour copier ce qui manque, utilise ton gestionnaire de fichiers ou ton outil de sauvegarde habituel.
