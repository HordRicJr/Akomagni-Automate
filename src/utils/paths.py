"""
Gestionnaire centralisé des chemins de l'application.

Compatible avec :
- Exécution normale (python src/ui/app.py)
- PyInstaller bundle (sys._MEIPASS)
- Développement (édition directe)

Import : from src.utils.paths import Paths
"""

from __future__ import annotations

import sys
from pathlib import Path


def _resolve_project_root() -> Path:
    """Résout la racine du projet quelque soit le contexte d'exécution.

    En mode PyInstaller (.exe), sys._MEIPASS pointe vers le dossier temporaire
    où les fichiers sont extraits. On y cherche les assets.
    En mode normal, on remonte depuis ce fichier.
    """
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        # Contexte PyInstaller : racine = dossier de l'exécutable
        return Path(sys.executable).parent.resolve()
    # Contexte développement : remonte de src/utils/ → src/ → racine
    return Path(__file__).resolve().parents[2]


class _Paths:
    """Singleton de résolution des chemins de l'application."""

    def __init__(self) -> None:
        self._root = _resolve_project_root()

    # --- Racine ---

    @property
    def project_root(self) -> Path:
        """Racine absolue du projet."""
        return self._root

    # --- Sources ---

    @property
    def src_dir(self) -> Path:
        return self._root / "src"

    @property
    def ui_assets_dir(self) -> Path:
        """Assets UI (HTML, JS, CSS, images)."""
        return self._root / "src" / "ui" / "assets"

    @property
    def chat_html(self) -> Path:
        return self._root / "src" / "ui" / "chat.html"

    @property
    def graph_html(self) -> Path:
        return self._root / "src" / "ui" / "graph.html"

    # --- Données (SQLite, ChromaDB) ---

    @property
    def data_dir(self) -> Path:
        """Répertoire des bases de données locales (SQLite + ChromaDB global)."""
        d = self._root / "data"
        d.mkdir(parents=True, exist_ok=True)
        return d

    @property
    def sqlite_path(self) -> Path:
        return self.data_dir / "tasks.db"

    @property
    def chroma_path(self) -> Path:
        return self.data_dir / "chroma"

    # --- Modèles LLM ---

    @property
    def models_dir(self) -> Path:
        d = self._root / "models"
        d.mkdir(parents=True, exist_ok=True)
        return d

    # --- Bac à sable agents ---

    @property
    def workspace_target(self) -> Path:
        """Dossier exclusif des agents. SEUL dossier où ils peuvent écrire."""
        d = self._root / "workspace_target"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def task_workspace(self, task_id: str) -> Path:
        """Retourne (et crée) le sous-dossier isolé d'une tâche spécifique.

        Args:
            task_id: Identifiant unique de la tâche.

        Returns:
            Chemin absolu résolu et créé.
        """
        d = self.workspace_target / task_id
        d.mkdir(parents=True, exist_ok=True)
        return d

    def resolve_safe_path(self, base: Path, relative: str) -> Path | None:
        """Résout un chemin relatif en s'assurant qu'il reste dans `base`.

        Empêche les path traversal attacks (../../src/).

        Args:
            base: Dossier racine autorisé.
            relative: Chemin relatif fourni par l'agent.

        Returns:
            Chemin absolu sûr, ou None si le chemin tente une évasion.
        """
        try:
            resolved = (base / relative).resolve()
            resolved.relative_to(base.resolve())  # Lève ValueError si hors sandbox
            return resolved
        except ValueError:
            return None


# Singleton global importable partout
Paths = _Paths()
