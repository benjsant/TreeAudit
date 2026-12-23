TreeAudit trie et explique le contenu de tes disques, **sans jamais rien supprimer ni modifier**. Il tourne sur ta machine, sans Internet.

## Nouveau dans la 1.1.0

- **📄 Voir le texte d'un fichier** : la fiche d'un fichier texte (notes, `.txt`, `.md`, `.log`, `.csv`, code, configuration…) propose « Voir le texte ». TreeAudit montre le début du fichier (64 Kio au plus), en lecture seule, sans rien interpréter : une balise reste du texte, un caractère invisible ou piégé est écrit en clair. Un fichier binaire est refusé. Pour un fichier au nom de secret (`.env`, clé SSH, `.pem`…), il demande d'abord. Rien n'est gardé ni envoyé.
- **TreeAudit n'ouvre ses pages qu'à toi** : sur un ordinateur partagé, un autre compte qui ouvre l'adresse de TreeAudit pendant qu'il tourne reçoit « Accès refusé ». C'est le système qui dit à qui appartient chaque connexion : rien à configurer, aucun mot de passe. (Pas en mode Docker.)
- Essayée sur Fedora, Linux Mint 22.3 et Linux Mint 27, avec un vrai second compte.

## Déjà dans la 1.0.0

Première version stable.

Ce que fait TreeAudit :

- **Bilan d'un disque ou d'un dossier** : ce qui prend de la place, par dossier, type et âge ; les erreurs de lecture sont dites, jamais cachées.
- **À nettoyer** : caches, fichiers temporaires, dossiers de compilation, bibliothèques recopiées, chacun avec sa raison et son niveau de confiance.
- **Doublons** et **🖼️ photos ressemblantes** (c'est ton navigateur qui ouvre les images : rien ne sort de ton ordinateur).
- **Ranger** : un plan de rangement par catégories (photos datées par leur prise de vue, documents, développement…), que tu ajustes, puis un script de rangement et son script d'annulation.
- **Archives vérifiées** d'un dossier, dans un dossier d'archives que tu choisis.
- Disques externes et clés USB détectés, lus en lecture seule.

TreeAudit ne supprime, ne déplace et ne modifie jamais rien : il te propose des commandes, que tu lances toi-même si tu es d'accord.

## Installer : rien à installer

1. Télécharge **`TreeAudit-x86_64.AppImage`** ci-dessous. Pour une machine sans Internet, copie ce fichier sur une clé USB.
2. Rends-le exécutable, une fois : clic droit sur le fichier → Propriétés → « Autoriser l'exécution » (ou `chmod +x TreeAudit-x86_64.AppImage`).
3. Double-clique dessus. Ton navigateur s'ouvre sur TreeAudit. Le bouton « ⏻ Quitter », en haut de la page, l'arrête.

Le fichier peut rester n'importe où. Ni Docker, ni Python, ni droits administrateur.

## Ce qu'il faut

- Linux sur PC (x86_64) avec un **noyau 6.7 ou plus récent** : Ubuntu 24.04, Linux Mint 22, Fedora 40 et plus récents. Sur un noyau plus ancien, TreeAudit refuse de démarrer plutôt que de tourner sans sa protection ; utilise alors la version Docker (guide, chapitre 1).
- FUSE, présent d'office sur ces systèmes. Sinon : `./TreeAudit-x86_64.AppImage --appimage-extract-and-run`.

## Vérifier le fichier (facultatif)

Dans le dossier du téléchargement, avec `SHA256SUMS` à côté :

```bash
sha256sum -c SHA256SUMS
```

La réponse doit être `TreeAudit-x86_64.AppImage: OK`, ou `TreeAudit-x86_64.AppImage: Réussi` sur un système en français.

## Documentation

Le guide complet est dans le dossier `docs/guide/` du projet.
