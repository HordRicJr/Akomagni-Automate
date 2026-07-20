"""
Script de téléchargement automatique des modèles GGUF.

Télécharge les fichiers .gguf depuis HuggingFace Hub dans le répertoire
local `models/`. Affiche la progression et vérifie l'intégrité des fichiers.

Usage :
    python -m scripts.setup_models
"""

from __future__ import annotations

import sys
from pathlib import Path

from loguru import logger

# Ajouter la racine du projet au path pour les imports internes
_project_root = Path(__file__).resolve().parents[1]
if str(_project_root) not in sys.path:
    sys.path.insert(0, str(_project_root))


def _configure_logger() -> None:
    """Configure loguru pour un affichage propre en console."""
    logger.remove()
    logger.add(
        sys.stderr,
        format=(
            "<green>{time:HH:mm:ss}</green> | "
            "<level>{level: <8}</level> | "
            "<cyan>{message}</cyan>"
        ),
        level="INFO",
        colorize=True,
    )


def download_models() -> None:
    """Télécharge tous les modèles GGUF définis dans la configuration.

    Utilise `huggingface_hub.hf_hub_download` qui gère automatiquement :
    - Le cache local (pas de re-téléchargement si le fichier existe déjà).
    - La reprise de téléchargement interrompu.
    - La vérification d'intégrité via les checksums.

    Les fichiers sont ensuite copiés (symlink ou hardlink) dans `models/`
    pour un accès direct par llama-cpp-python.
    """
    try:
        from huggingface_hub import hf_hub_download
    except ImportError:
        logger.error(
            "Le package 'huggingface-hub' n'est pas installé. "
            "Exécutez : pip install huggingface-hub"
        )
        sys.exit(1)

    from src.backend.core.config import settings

    models_dir = settings.models_dir
    models_dir.mkdir(parents=True, exist_ok=True)

    logger.info(f"Répertoire des modèles : {models_dir}")
    logger.info(f"Nombre de modèles à télécharger : {len(settings.available_models)}")
    logger.info("=" * 60)

    success_count = 0
    total = len(settings.available_models)

    for idx, model_spec in enumerate(settings.available_models, start=1):
        target_path = models_dir / model_spec.filename

        logger.info(
            f"[{idx}/{total}] Modèle : {model_spec.role.upper()} — "
            f"{model_spec.repo_id}"
        )
        logger.info(f"  Fichier : {model_spec.filename}")

        # Vérifier si le fichier existe déjà
        if target_path.exists():
            size_gb = target_path.stat().st_size / (1024**3)
            logger.success(
                f"  ✓ Déjà présent ({size_gb:.2f} Go). Téléchargement ignoré."
            )
            success_count += 1
            continue

        # Téléchargement via HuggingFace Hub
        try:
            logger.info("  ↓ Téléchargement en cours (cela peut prendre du temps)...")

            downloaded_path = hf_hub_download(
                repo_id=model_spec.repo_id,
                filename=model_spec.filename,
                local_dir=str(models_dir),
                local_dir_use_symlinks=False,  # Copie réelle pour la portabilité
                resume_download=True,
            )

            downloaded = Path(downloaded_path)
            if downloaded.exists():
                size_gb = downloaded.stat().st_size / (1024**3)
                logger.success(f"  ✓ Téléchargé avec succès ({size_gb:.2f} Go)")
                success_count += 1
            else:
                logger.error(f"  ✗ Fichier introuvable après téléchargement : {downloaded}")

        except Exception as exc:
            logger.error(f"  ✗ Erreur lors du téléchargement : {exc}")
            logger.warning("  → Vous pouvez relancer le script pour reprendre.")

        logger.info("-" * 60)

    # Résumé final
    logger.info("=" * 60)
    if success_count == total:
        logger.success(
            f"🎉 Tous les modèles ({success_count}/{total}) sont prêts !"
        )
    else:
        logger.warning(
            f"⚠ {success_count}/{total} modèles téléchargés. "
            f"Relancez le script pour les modèles manquants."
        )

    # Lister les fichiers présents
    logger.info("\nFichiers dans le répertoire des modèles :")
    for f in sorted(models_dir.glob("*.gguf")):
        size_gb = f.stat().st_size / (1024**3)
        logger.info(f"  📦 {f.name} ({size_gb:.2f} Go)")


def main() -> None:
    """Point d'entrée du script."""
    _configure_logger()
    logger.info("╔══════════════════════════════════════════════════╗")
    logger.info("║   Akomagni Automate — Setup des Modèles GGUF    ║")
    logger.info("╚══════════════════════════════════════════════════╝")
    download_models()


if __name__ == "__main__":
    main()
