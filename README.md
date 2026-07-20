# Akomagni Automate

Akomagni Automate est une architecture multi-agents locale, 100% offline, avec une interface desktop PySide6. Ce projet vise à fournir un environnement complet pour exécuter et gérer des agents autonomes localement sans dépendre de services cloud, garantissant ainsi la confidentialité des données.

## Fonctionnalités Principales
- **100% Offline** : Tous les modèles (LLM) s'exécutent en local.
- **Interface Desktop** : Interface graphique fluide construite avec PySide6.
- **Architecture Multi-Agents** : Système permettant la collaboration entre plusieurs agents.
- **Outils Intégrés** : Docker et Playwright pour l'interaction avec le système et le web.

## Prérequis
- Python 3.11 ou supérieur
- [uv](https://github.com/astral-sh/uv) (recommandé) ou `pip` pour gérer les dépendances

## Installation

### 1. Cloner le dépôt
```bash
git clone https://github.com/HordRicJr/Akomagni-Automate.git
cd Akomagni-Automate
```

### 2. Créer un environnement virtuel et installer les dépendances
Si vous utilisez `uv` (recommandé pour sa rapidité) :
```bash
uv venv
# Activer l'environnement (Windows)
.venv\Scripts\activate
# Installer les dépendances
uv pip install -e .
```

Si vous utilisez `pip` classique :
```bash
python -m venv venv
# Activer l'environnement (Windows)
venv\Scripts\activate
# Installer les dépendances
pip install -e .
```

### 3. Configurer l'environnement
Copiez le fichier `.env.example` en `.env` (s'il existe) ou créez un fichier `.env` à la racine pour y stocker vos variables d'environnement.
```bash
# Exemple (sous bash ou PowerShell)
cp .env.example .env
```
*(Le fichier `.env` est ignoré par Git pour sécuriser vos données)*

### 4. Télécharger les Modèles
Vous devez télécharger les modèles nécessaires pour faire fonctionner les agents localement :
```bash
python -m scripts.setup_models
# ou via le script configuré (si vous avez installé le projet avec pip install -e .)
setup-models
```

## Lancement de l'Application

Le projet contient à la fois un backend et une interface utilisateur (UI). Vous pouvez les lancer via les scripts fournis (assurez-vous d'avoir activé votre environnement virtuel) :

### Lancer le Backend (API)
```bash
run-backend
```

### Lancer l'Interface Graphique (UI)
```bash
run-ui
```

## Contribuer
Ce projet est open source et les contributions sont les bienvenues ! 
Veuillez consulter le fichier [CONTRIBUTING.md](CONTRIBUTING.md) pour comprendre l'architecture du projet et les règles de collaboration.
