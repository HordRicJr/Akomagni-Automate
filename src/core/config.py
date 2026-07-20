"""
Configuration centrale de l'application Akomagni Automate.

Utilise pydantic-settings pour charger les paramètres depuis les variables
d'environnement ou un fichier .env, avec des valeurs par défaut sensibles
pour un fonctionnement 100% local.

Compatible PyInstaller : les chemins sont résolus dynamiquement via
src.utils.paths.Paths (gère sys._MEIPASS en mode bundle).
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings


# ---------------------------------------------------------------------------
# Chemins de base — compatibles PyInstaller
# ---------------------------------------------------------------------------

def _resolve_root() -> Path:
    """Résout la racine du projet en tenant compte du contexte PyInstaller."""
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(sys.executable).parent.resolve()
    # Remonte depuis src/core/config.py → src/core/ → src/ → racine
    return Path(__file__).resolve().parents[2]

_PROJECT_ROOT = _resolve_root()


class ModelSpec(BaseSettings):
    """Spécification d'un modèle GGUF à télécharger et utiliser."""

    repo_id: str = Field(..., description="ID du dépôt HuggingFace (ex: TheBloke/...)")
    filename: str = Field(..., description="Nom du fichier .gguf dans le dépôt")
    role: Literal["coder", "general", "reasoning"] = Field(
        ..., description="Rôle fonctionnel du modèle dans le pipeline d'agents"
    )
    context_length: int = Field(
        default=4096, description="Longueur de contexte en tokens"
    )
    gpu_layers: int = Field(
        default=0,
        description="Nombre de couches à décharger sur le GPU (0 = CPU only)",
    )


class Settings(BaseSettings):
    """Paramètres globaux de l'application."""

    # --- Chemins ---
    project_root: Path = Field(default=_PROJECT_ROOT)
    models_dir: Path = Field(
        default=_PROJECT_ROOT / "models",
        description="Répertoire local contenant les fichiers .gguf",
    )
    data_dir: Path = Field(
        default=_PROJECT_ROOT / "data",
        description="Répertoire pour SQLite et ChromaDB (mémoire globale)",
    )
    workspace_target_dir: Path = Field(
        default=_PROJECT_ROOT / "workspace_target",
        description="Bac à sable exclusif des agents — seul dossier où ils peuvent écrire.",
    )

    # --- FastAPI ---
    api_host: str = Field(default="127.0.0.1")
    api_port: int = Field(default=8420)

    # --- LLM ---
    max_ram_budget_gb: float = Field(
        default=12.0,
        description="Budget RAM/VRAM maximal pour les modèles (en Go). "
        "Laisse ~4 Go pour l'OS + l'application.",
    )
    default_gpu_layers: int = Field(
        default=0,
        description="Couches GPU par défaut si un GPU compatible est détecté.",
    )

    # --- Circuit Breaker ---
    circuit_breaker_max_retries: int = Field(
        default=3,
        description="Nombre maximal de tentatives avant ECHEC.",
    )

    # --- Mémoire ---
    chroma_collection_name: str = Field(default="agent_memory")
    sqlite_db_name: str = Field(default="tasks.db")

    # --- Docker ---
    docker_image: str = Field(
        default="python:3.12-slim",
        description="Image Docker utilisée pour l'isolation des commandes shell.",
    )
    docker_timeout_seconds: int = Field(default=120)

    # --- Modèles pré-configurés ---
    @property
    def available_models(self) -> list[ModelSpec]:
        """Retourne la liste des modèles GGUF disponibles pour le système.

        Sélection optimisée pour 16 Go de RAM :
        - Qwen2.5-Coder 7B (Q4_K_M) : meilleur modèle open-source pour le code.
        - Mistral 7B Instruct v0.3 (Q4_K_M) : excellent modèle généraliste.
        - DeepSeek-R1-Distill-Qwen 7B (Q4_K_M) : raisonnement avancé.
        """
        return [
            ModelSpec(
                repo_id="Qwen/Qwen2.5-Coder-7B-Instruct-GGUF",
                filename="qwen2.5-coder-7b-instruct-q4_k_m.gguf",
                role="coder",
                context_length=8192,
                gpu_layers=self.default_gpu_layers,
            ),
            ModelSpec(
                repo_id="MaziyarPanahi/Mistral-7B-Instruct-v0.3-GGUF",
                filename="Mistral-7B-Instruct-v0.3.Q4_K_M.gguf",
                role="general",
                context_length=8192,
                gpu_layers=self.default_gpu_layers,
            ),
            ModelSpec(
                repo_id="bartowski/DeepSeek-R1-Distill-Qwen-7B-GGUF",
                filename="DeepSeek-R1-Distill-Qwen-7B-Q4_K_M.gguf",
                role="reasoning",
                context_length=8192,
                gpu_layers=self.default_gpu_layers,
            ),
        ]

    model_config = {"env_prefix": "AKOMAGNI_", "env_file": ".env", "extra": "ignore"}


# Singleton global — importable via `from src.core.config import settings`
settings = Settings()

# Crée les répertoires nécessaires au démarrage
os.makedirs(settings.models_dir, exist_ok=True)
os.makedirs(settings.data_dir, exist_ok=True)
os.makedirs(settings.workspace_target_dir, exist_ok=True)
