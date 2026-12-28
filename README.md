# Nexus Downloader

Téléchargez n'importe quel mod de [Nexus Mods](https://www.nexusmods.com), de n'importe quel jeu, ou une collection entière, puis installez-les dans [Vortex](https://www.nexusmods.com/vortex) d'un clic. Pour Windows 10 et 11.

Projet indépendant, sans lien avec Nexus Mods ni Vortex.

![Page d'un mod](docs/screenshot.png)

## Installation

1. Téléchargez `NexusDownloader-Setup-….exe` depuis la page [Releases](../../releases/latest).
2. Lancez-le. Il s'installe pour vous seul, sans droits d'administrateur.

Le programme n'est pas signé : si Windows affiche « Windows a protégé votre ordinateur », cliquez sur **Informations complémentaires**, puis **Exécuter quand même**. Au premier lancement, un antivirus peut aussi prendre une minute pour l'analyser.

Pour le retirer : Paramètres de Windows → Applications → Nexus Downloader → Désinstaller.

## Utilisation

1. **Trouvez le mod.** Collez son lien Nexus (page du mod, fichier précis, collection ou lien `nxm://`), ou tapez son nom. Le bouton « Tous les jeux » limite la recherche à un jeu.
2. **Choisissez les fichiers.** Le fichier principal est déjà coché ; les fichiers optionnels, les anciennes versions et les mods requis sont sur la même page.
3. **Cliquez sur « Télécharger ».** La première fois, connectez-vous à Nexus Mods dans la fenêtre qui s'ouvre : c'est sa page officielle, l'application ne voit pas votre mot de passe.
4. **Cliquez sur « Installer dans Vortex »**, ou cochez « Installer dans Vortex une fois téléchargé » pour que ce soit automatique.

Les téléchargements se mettent en pause, reprennent là où ils en étaient (même après avoir fermé l'application) et sont vérifiés. Quand Vortex gère le jeu, ils vont dans son dossier de téléchargement ; sinon dans `Téléchargements\Nexus Mods\<jeu>`. « Changer… » choisit un autre dossier pour ce jeu.

### Vortex

- Le bouton apparaît pour les jeux que Vortex gère, et pour les archives `.zip`, `.7z` et `.rar`.
- Vortex installe pour le jeu ouvert à ce moment-là. S'il est ouvert sur un autre jeu, l'application vous demande d'abord d'en changer ; s'il est fermé, elle l'ouvre sur le bon.
- Si le mod pose des questions (options d'installation), répondez dans la fenêtre de Vortex.

### Collections

Une fois les archives téléchargées, « Installer dans Vortex » lui donne la collection : cliquez sur « Install Now » dans sa fenêtre, il reprend les fichiers au lieu de les retélécharger. Pour cela, laissez-les aller dans le dossier de téléchargement de Vortex, et ouvrez la collection par son lien ou depuis l'accueil.

Les collections déjà ajoutées à Vortex apparaissent sur l'accueil. S'il leur manque des mods, téléchargez-les ici, puis cliquez sur « Resume » dans l'onglet Collections de Vortex.

Les mods hébergés hors de Nexus ne sont pas téléchargés : la page de la collection les liste avec leurs liens, et Vortex vous guide pour les prendre quand il installe la collection.

## Votre compte

> Avec un compte gratuit, automatiser les téléchargements va à l'encontre des conditions d'utilisation de Nexus Mods : c'est votre compte qui est exposé.

La session Nexus et les réglages restent sur votre ordinateur, dans `%LOCALAPPDATA%\Nexus Downloader`. « Se déconnecter » (en haut à droite) efface la session.

## Ligne de commande

Les mêmes fonctions existent sans fenêtre, avec Python 3.10 ou plus récent :

```bash
pip install requests certifi pillow
python nexus_downloader.pyw                                                   # l'application
python download_mods.py --mod https://www.nexusmods.com/stardewvalley/mods/2400 --dest dossier
python download_mods.py --collection collection.json --dest dossier --check   # ce qui manque
python download_mods.py --collection collection.json --dest dossier
python fetch_collection.py --collection-slug qdurkx                           # crée collection.json
```

La session vient de `cookies.txt` (ligne « Cookie » du navigateur, export `cookies.txt` ou « Copy as cURL »), ou de `NEXUS_API_KEY` pour les comptes Premium. Lancée ainsi, l'application garde ses réglages à côté des scripts. `python download_mods.py --help` décrit toutes les options.

## Développement

| Fichier | Rôle |
| --- | --- |
| `nexus_downloader.pyw` | fenêtre principale |
| `pages.py`, `dialogs.py`, `downloads.py`, `ui.py` | pages, boîtes de dialogue, panneau des téléchargements, apparence |
| `catalog.py` | recherche de mods et de jeux, lecture des liens |
| `download_mods.py` | moteur de téléchargement et ligne de commande |
| `nexus.py` | accès à Nexus Mods, téléchargement vérifié et repris |
| `login.py` | connexion par le navigateur |
| `vortex.py` | dossiers et collections de Vortex, installation d'une archive ou d'une collection |
| `fetch_collection.py`, `install_list.py`, `unzip_mods.py` | scripts d'origine : collection depuis l'API, liste de liens, décompression |

```bash
python tests/test_engine.py                        # tests, sans Internet ni compte
pip install pyinstaller && python installer/build.py   # crée dist/NexusDownloader-Setup-….exe (Inno Setup 6 requis)
```

## Licence

[MIT](LICENSE). Basé sur « Nexus Mod Collection Downloader » de Joy Yeh.
