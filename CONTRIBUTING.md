# Guide de Contribution (Architecture & Collaboration)

Merci de l'intérêt que vous portez à **Akomagni Automate** ! Ce document détaille l'architecture du projet et explique comment vous pouvez contribuer au développement.

## Architecture du Projet

Akomagni Automate repose sur une architecture modulaire et locale.

### Structure des Dossiers

- `src/` : Le cœur du code source.
  - `src/backend/` : Contient l'API FastAPI et la logique serveur.
  - `src/ui/` : Contient l'interface utilisateur développée avec PySide6.
  - `src/_legacy_backend/` : Ancien code backend conservé pour compatibilité ou référence.
  - `src/utils/` : Fonctions utilitaires diverses.
- `scripts/` : Scripts d'installation et de configuration (ex: téléchargement de modèles).
- `models/` : Dossier (ignoré par Git) où sont stockés les modèles LLM locaux (ex: `.gguf`).
- `data/` : Dossier pour les données locales (base de données vectorielle ChromaDB, etc.).
- `tests/` : Scripts de test (à ajouter si non existant).

### Composants Clés

1. **Backend API (FastAPI)** : Gère les requêtes entre l'interface utilisateur et le moteur LLM. Il est conçu pour être performant et asynchrone.
2. **Moteur LLM (llama-cpp-python)** : Responsable de l'exécution des modèles de langage en local sur CPU/GPU, assurant le traitement offline.
3. **Mémoire (ChromaDB)** : Fournit une mémoire persistante et des capacités RAG (Retrieval-Augmented Generation) aux agents en stockant les informations sous forme d'embeddings.
4. **Interface Graphique (PySide6)** : Application desktop pour visualiser et interagir avec les agents de manière intuitive.
5. **Outils d'Agents** : Intégration d'outils tels que Docker (pour exécuter du code isolé) et Playwright (pour l'automatisation web et la collecte de données).

## Comment Contribuer ?

Le projet étant open source, vos contributions sont essentielles. Voici comment vous pouvez nous aider :

### 1. Signaler des Bugs ou Proposer des Fonctionnalités
- Ouvrez une **Issue** sur le dépôt Github.
- Décrivez le problème avec un maximum de détails (logs, OS, version de Python).
- Pour une nouvelle fonctionnalité, expliquez clairement le cas d'usage et les bénéfices pour le projet.

### 2. Soumettre du Code (Pull Requests)

#### Préparation
1. **Forkez** le dépôt et clonez votre fork localement.
2. Créez une branche pour votre fonctionnalité ou correction de bug :
   ```bash
   git checkout -b feature/ma-nouvelle-fonctionnalite
   ```
   ou
   ```bash
   git checkout -b fix/correction-bug
   ```

#### Développement
1. Assurez-vous de respecter les standards de code du projet.
2. Commentez votre code, en particulier là où la logique est complexe.
3. Testez vos modifications localement (UI et Backend) pour vous assurer de ne pas introduire de régressions.

#### Soumission
1. Commitez vos changements avec un message clair :
   ```bash
   git commit -m "feat: ajout de la fonctionnalité X"
   ```
2. Poussez votre branche sur votre fork :
   ```bash
   git push origin feature/ma-nouvelle-fonctionnalite
   ```
3. Ouvrez une **Pull Request (PR)** vers la branche `main` du dépôt officiel.
4. Un mainteneur révisera votre code. Soyez prêt à discuter et à apporter des modifications si nécessaire.

## Conventions de Code
- **Formatage** : Le projet utilise des standards Python classiques. Nous recommandons d'utiliser des formateurs comme `black` ou `ruff`.
- **Typage** : Utilisez le typage statique (`Type Hints`) autant que possible.
- **Variables d'Environnement** : Ne commitez jamais vos clés API ou informations sensibles. Utilisez le fichier `.env` qui est ignoré par Git.

Encore merci pour votre aide pour faire grandir Akomagni Automate !
