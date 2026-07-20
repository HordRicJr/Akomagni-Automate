"""
Script de packaging PyInstaller pour Akomagni Automate.

Usage :
    python build_exe.py              # Build complet
    python build_exe.py --dry-run    # Afficher la commande sans l'exécuter
    python build_exe.py --onefile    # Bundle en un seul .exe (plus lent au démarrage)
    python build_exe.py --onedir     # Bundle en dossier distributable (par défaut)

Structure du bundle :
    dist/
    └── AkomagniAutomate/
        ├── AkomagniAutomate.exe     # Exécutable principal
        ├── models/                  # Modèles GGUF (copiés depuis models/)
        ├── data/                    # Initialisé vide (SQLite + ChromaDB créés au runtime)
        ├── workspace_target/        # Bac à sable agents (vide à la distribution)
        └── src/ui/                  # Assets HTML/CSS/JS du chat et du graphe

Notes PyInstaller :
    - Les chemins dynamiques (data/, models/) sont résolus via sys._MEIPASS
      en mode bundle, ou via __file__ en mode développement.
    - llama-cpp-python contient des DLLs natives — les hooks les incluent.
    - ChromaDB utilise des bibliothèques C++ (hnswlib) — incluses via hook-chromadb.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path


# ---------------------------------------------------------------------------
# Chemins de base
# ---------------------------------------------------------------------------

PROJECT_ROOT = Path(__file__).resolve().parent
SRC_DIR = PROJECT_ROOT / "src"
UI_DIR = SRC_DIR / "ui"
MODELS_DIR = PROJECT_ROOT / "models"
DATA_DIR = PROJECT_ROOT / "data"
WORKSPACE_TARGET_DIR = PROJECT_ROOT / "workspace_target"
DIST_DIR = PROJECT_ROOT / "dist"
BUILD_DIR = PROJECT_ROOT / "build_tmp"

ENTRY_POINT = SRC_DIR / "ui" / "app.py"
APP_NAME = "AkomagniAutomate"


# ---------------------------------------------------------------------------
# Data files à embarquer dans le bundle
# ---------------------------------------------------------------------------

def build_data_args() -> list[str]:
    """Construit la liste des --add-data pour PyInstaller.

    Format : source;destination (Windows) ou source:destination (Linux/Mac)
    On utilise le séparateur natif de PyInstaller (';' sur Windows).
    """
    sep = ";" if sys.platform == "win32" else ":"

    data_pairs = [
        # Assets HTML/CSS/JS du composant Chat
        (str(UI_DIR / "chat.html"),     f"src/ui"),
        (str(UI_DIR / "graph.html"),    f"src/ui"),
        # Assets images/icones
        (str(UI_DIR / "assets"),        f"src/ui/assets"),
    ]

    # Inclure les modèles GGUF si présents (optionnel — lourd)
    # Décommentez si vous voulez un bundle auto-suffisant (peut dépasser 10 Go)
    # if MODELS_DIR.exists():
    #     for gguf in MODELS_DIR.glob("*.gguf"):
    #         data_pairs.append((str(gguf), "models"))

    args = []
    for src, dst in data_pairs:
        if Path(src).exists():
            args += ["--add-data", f"{src}{sep}{dst}"]
        else:
            print(f"[build_exe] AVERTISSEMENT : chemin introuvable, ignoré : {src}")

    return args


# ---------------------------------------------------------------------------
# Hidden imports (modules non détectés par PyInstaller)
# ---------------------------------------------------------------------------

HIDDEN_IMPORTS = [
    # pydantic-settings utilise des imports dynamiques
    "pydantic_settings",
    "pydantic.v1",
    # FastAPI / Uvicorn
    "uvicorn.loops.auto",
    "uvicorn.lifespan.on",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.websockets.auto",
    # ChromaDB
    "chromadb",
    "chromadb.db.impl.sqlite",
    "chromadb.segment.impl.vector.local_hnsw",
    "chromadb.segment.impl.metadata.sqlite",
    # llama-cpp-python
    "llama_cpp",
    # PySide6 WebEngine (si utilisé)
    "PySide6.QtWebEngineWidgets",
    "PySide6.QtWebEngineCore",
    "PySide6.QtWebChannel",
    # Loguru
    "loguru",
    # httpx / websockets
    "httpx",
    "websockets",
    "websockets.sync",
    "websockets.sync.client",
    # Autres
    "docutils",
    "pkg_resources",
]


# ---------------------------------------------------------------------------
# Exclusions (pour réduire la taille du bundle)
# ---------------------------------------------------------------------------

EXCLUDES = [
    "tkinter",
    "matplotlib",
    "notebook",
    "IPython",
    "scipy",
    "numpy.testing",
    "pytest",
    "setuptools",
    "pip",
    "_pytest",
]


# ---------------------------------------------------------------------------
# Construction de la commande PyInstaller
# ---------------------------------------------------------------------------

def build_command(onefile: bool = False) -> list[str]:
    """Construit la liste d'arguments pour PyInstaller."""
    cmd = [
        sys.executable, "-m", "PyInstaller",
        str(ENTRY_POINT),
        "--name", APP_NAME,
        "--distpath", str(DIST_DIR),
        "--workpath", str(BUILD_DIR),
        "--specpath", str(PROJECT_ROOT),
        "--noconfirm",              # Écraser sans confirmation
        "--clean",                  # Nettoyer le build précédent
        "--log-level", "INFO",
    ]

    # Mode bundle
    if onefile:
        cmd.append("--onefile")
        print("[build_exe] Mode : --onefile (un seul .exe, démarrage plus lent)")
    else:
        cmd.append("--onedir")
        print("[build_exe] Mode : --onedir (dossier distributable, démarrage rapide)")

    # Icône (optionnel)
    icon_path = UI_DIR / "assets" / "icon.ico"
    if icon_path.exists():
        cmd += ["--icon", str(icon_path)]
        print(f"[build_exe] Icône : {icon_path}")
    else:
        print(f"[build_exe] INFO : Aucune icône trouvée à {icon_path}")

    # Data files
    cmd += build_data_args()

    # Hidden imports
    for hi in HIDDEN_IMPORTS:
        cmd += ["--hidden-import", hi]

    # Exclusions
    for ex in EXCLUDES:
        cmd += ["--exclude-module", ex]

    return cmd


# ---------------------------------------------------------------------------
# Post-build : créer les dossiers vides nécessaires au runtime
# ---------------------------------------------------------------------------

def post_build_setup(onefile: bool) -> None:
    """Crée les dossiers que l'application attend au démarrage.

    En mode onedir, ces dossiers sont créés à côté de l'exécutable.
    En mode onefile, ils sont créés à côté du .exe déployé.
    """
    if onefile:
        dist_root = DIST_DIR
    else:
        dist_root = DIST_DIR / APP_NAME

    folders_to_create = [
        dist_root / "data",
        dist_root / "data" / "chroma",
        dist_root / "models",
        dist_root / "workspace_target",
    ]

    for folder in folders_to_create:
        folder.mkdir(parents=True, exist_ok=True)
        # Gitkeep pour garder les dossiers vides dans le bundle
        (folder / ".gitkeep").touch(exist_ok=True)
        print(f"[build_exe] Dossier créé : {folder}")

    # Créer un README dans workspace_target pour l'utilisateur final
    readme = dist_root / "workspace_target" / "README.txt"
    readme.write_text(
        "Ce dossier est le bac à sable exclusif des agents IA.\n"
        "Vos projets générés apparaîtront ici, dans des sous-dossiers dédiés.\n"
        "Ne modifiez pas ce fichier.\n",
        encoding="utf-8",
    )

    print(f"\n[build_exe] Post-build terminé. Bundle disponible dans : {dist_root}")


# ---------------------------------------------------------------------------
# Point d'entrée
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(
        description="Script de build PyInstaller pour Akomagni Automate"
    )
    parser.add_argument(
        "--onefile", action="store_true",
        help="Créer un seul .exe autonome (plus lent au démarrage)"
    )
    parser.add_argument(
        "--onedir", action="store_true", default=True,
        help="Créer un dossier distributable (par défaut, démarrage rapide)"
    )
    parser.add_argument(
        "--dry-run", action="store_true",
        help="Afficher la commande sans l'exécuter"
    )
    args = parser.parse_args()

    # --onefile prend la priorité sur --onedir
    onefile = args.onefile

    print("=" * 60)
    print(f"  Akomagni Automate — Build EXE")
    print(f"  Racine projet : {PROJECT_ROOT}")
    print(f"  Mode : {'--onefile' if onefile else '--onedir'}")
    print("=" * 60)

    # Vérifier PyInstaller
    try:
        import PyInstaller  # noqa: F401
    except ImportError:
        print("\n[build_exe] ERREUR : PyInstaller n'est pas installé.")
        print("  Installez-le avec : pip install pyinstaller")
        sys.exit(1)

    cmd = build_command(onefile=onefile)

    if args.dry_run:
        print("\n[DRY-RUN] Commande qui serait exécutée :")
        print("  " + " ".join(cmd))
        return

    print(f"\n[build_exe] Lancement de PyInstaller...")
    result = subprocess.run(cmd, check=False)

    if result.returncode != 0:
        print(f"\n[build_exe] ECHEC du build (code {result.returncode})")
        sys.exit(result.returncode)

    print("\n[build_exe] Build réussi.")
    post_build_setup(onefile=onefile)


if __name__ == "__main__":
    main()
