# 📜 Changelog - Atelier CC2

> *Suivi des changements et des versions du projet*

---

## 📋 Format

Ce changelog suit les conventions de [Keep a Changelog](https://keepachangelog.com/fr/1.0.0/).

Les versions suivent la [Semantic Versioning](https://semver.org/) : `MAJOR.MINOR.PATCH`
- **MAJOR** : Changements incompatibles avec les versions précédentes
- **MINOR** : Ajout de fonctionnalités (rétrocompatibles)
- **PATCH** : Corrections de bugs (rétrocompatibles)

---

## 🚀 [Unreleased]

### ✨ Ajouté
- **Tranchage IA** : l'atelier mesure la pièce, la montre à l'IA (deux images, Mistral), corrige sa proposition d'après les mesures, tranche plusieurs réglages pour de vrai et garde le meilleur. Sans IA, les règles de l'atelier font le même travail.
- **Contrôle CC2** : chaque G-code est relu avant l'impression (plateau et buse à la bonne température, débit limité, avance de pression, nivellement, limites du plateau, réglages CANVAS, arrêt des chauffes).
- **Fabriquer** : la fabrication étape par étape en 3D (matériel, impression couche par couche, décollage, assemblage des pièces), avec les actions de chaque étape, les étapes faites cochées et chaque pièce téléchargeable en STL.
- **Éditeur** (fenêtre 3D) : une pièce créée sur mesure se rouvre avec ses réglages, l'aperçu suit les curseurs et chaque enregistrement fait une nouvelle version (`recettes.py`) ; pour tout modèle, taille, vue en coupe et pièces écartées.
- **Essayer** (fenêtre 3D) : lumière du jour ou de nuit, lampe dedans ou derrière (calculée d'après l'épaisseur de plastique), couleurs des bobines chargées, objet repère pour la taille, photo personnelle en décor.
- Nouvelle interface : tableau de bord autour de la caméra, bandeau aux couleurs des bobines chargées, outils 3D nommés, réglages en trois étapes, quatre thèmes, textes anglais complétés.

### 🛡️ Stabilité
- Modèles peints : aperçu, analyse et préparation plus rapides (chaque code de couleur n'est décodé qu'une fois) ; séparation par couleur plus rapide (les points hors du modèle ne sont plus calculés).
- Mémoire rendue au système après chaque gros modèle ou G-code (`sante.py`) ; un même G-code n'est plus lu deux fois ; deux tranchages à la fois au plus.
- Un fichier de suivi abîmé (stock, bibliothèque, file, entretien) est mis de côté au lieu d'être écrasé ; vignettes et modèles sont écrits en une fois.
- Service : relance automatique si l'atelier se fige, essais de plus en plus espacés si le port est pris, avec un message clair.
- Un problème de l'atelier n'est plus annoncé comme « Imprimante muette », et une erreur du serveur n'affiche plus « Prête ».
- Sur téléphone, le message de fin d'impression (« Faire le bilan ») ne recouvre plus le bouton « Préparer l'impression ».

### 🐛 Corrigé (tranchage)
- Plateau laissé froid pour une matière non prévue sur le plateau choisi : refusé, avec les plateaux possibles.
- Pièce multicolore large refusée faute de place pour la tour d'essuyage ; modèles colorés aux sommets dédoublés refusés par OrcaSlicer (-100).
- TPU mélangé à une autre matière et températures incompatibles : messages clairs, en français.
- Usage « Détaillé » : 3 parois, comme le profil Elegoo.

### ✨ Ajouté (outillage)
- Ajout des outils de linting : ruff, mypy, black, isort
- Configuration CI/CD améliorée avec linting automatisé
- Fichiers de configuration : `.ruff.toml`, `.mypy.ini`, `.pre-commit-config.yaml`
- Commandes Makefile étendues : `make lint`, `make format`, `make check`, `make all`

### 🔧 Modifié
- Mise à jour de `pyproject.toml` avec les dépendances de développement
- Mise à jour de `.github/workflows/ci.yml` pour inclure le linting
- Amélioration de la configuration des tests

### 🐛 Corrigé
- Correction des tests nécessitant OrcaSlicer (en attente de libopengl0)

---

## 🏷️ [0.2.0] - 2024-11-22

### ✨ Ajouté
- **Phase 1 - Stabilité & Portabilité** (en cours)
  - ✅ R1.1: Dockerisation complète avec Makefile
  - ✅ R1.2: Guide d'installation WSL2 pour Windows
  - ✅ R1.3: Mode Safe Firmware pour CC2
  - ✅ R1.4: Outil `cc2 doctor` étendu
- ROADMAP.md complète avec 5 phases de développement
- PROGRESS.md pour le suivi des tâches
- CONTRIBUTING.md détaillé
- Infrastructure de contribution complète

### 🔧 Modifié
- Amélioration de la documentation
- Structure du projet optimisée
- Configuration Docker améliorée

---

## 🏷️ [0.1.0] - 2024-11-20

### ✨ Ajouté
- Version initiale de l'Atelier CC2
- Fonctionnalités de base :
  - Préparation des modèles 3D multicolores
  - Intégration avec OrcaSlicer
  - Tableau de bord web
  - Suivi des impressions
  - Caméra avec détection IA (Obico)
  - Notifications
  - Galerie des impressions
  - Assistant IA
  - Mode simulateur

### 📝 Documentation
- README.md (FR/EN)
- Guides techniques (14 guides)
- Documentation de l'API

---

## 📊 Statistiques

| Version | Date | Commits | Contributeurs | Lignes de code |
|---------|------|---------|---------------|----------------|
| 0.2.0 | 2024-11-22 | +10 | 1 | ~13,061 |
| 0.1.0 | 2024-11-20 | Initial | 1 | ~12,000 |

---

## 🎯 Roadmap

Voir [ROADMAP.md](ROADMAP.md) pour les versions futures.

---

## 📦 Comment contribuer

Voir [CONTRIBUTING.md](CONTRIBUTING.md) pour les instructions de contribution.

---

*Ce changelog est généré manuellement et maintenu par la communauté Atelier CC2.*
