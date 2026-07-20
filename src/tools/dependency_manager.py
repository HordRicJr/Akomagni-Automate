import asyncio
from pathlib import Path
from loguru import logger
from typing import Callable, Any, Optional

class DependencyManager:
    """Gère l'installation automatique des dépendances sur la machine locale."""
    
    def __init__(self, workspace_dir: str | Path):
        self.workspace_dir = Path(workspace_dir)

    async def install_dependencies(self, on_progress: Optional[Callable[[str], None]] = None) -> bool:
        """Détecte les manifestes de dépendances et lance l'installation.
        
        Args:
            on_progress: Callback pour envoyer des logs d'installation (ex: à l'UI).
            
        Returns:
            True si tout s'est bien passé (ou s'il n'y a rien à installer), False en cas d'erreur.
        """
        if not self.workspace_dir.exists():
            return False

        overall_success = True

        # Node.js
        pkg_json = self.workspace_dir / "package.json"
        if pkg_json.exists():
            if on_progress:
                on_progress("Installation des dépendances Node.js (npm install)...")
            logger.info(f"DependencyManager: npm install dans {self.workspace_dir}")
            res = await self._run_command("npm install --no-audit --no-fund")
            if not res:
                if on_progress:
                    on_progress("Échec de l'installation Node.js.")
                overall_success = False
            else:
                if on_progress:
                    on_progress("Dépendances Node.js installées avec succès.")

        # Python
        req_txt = self.workspace_dir / "requirements.txt"
        if req_txt.exists():
            if on_progress:
                on_progress("Installation des dépendances Python (pip install)...")
            logger.info(f"DependencyManager: pip install dans {self.workspace_dir}")
            res = await self._run_command("python -m pip install -r requirements.txt")
            if not res:
                if on_progress:
                    on_progress("Échec de l'installation Python.")
                overall_success = False
            else:
                if on_progress:
                    on_progress("Dépendances Python installées avec succès.")

        return overall_success

    async def _run_command(self, command: str) -> bool:
        """Exécute une commande shell de manière asynchrone."""
        try:
            process = await asyncio.create_subprocess_shell(
                command,
                cwd=str(self.workspace_dir),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE
            )
            stdout, stderr = await process.communicate()
            
            if process.returncode != 0:
                logger.error(f"Commande échouée [{command}]: {stderr.decode('utf-8', errors='replace')}")
                return False
            
            logger.debug(f"Commande réussie [{command}]: {stdout.decode('utf-8', errors='replace')[:500]}...")
            return True
        except Exception as e:
            logger.error(f"Erreur lors de l'exécution de [{command}]: {e}")
            return False
