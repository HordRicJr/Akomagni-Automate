"""
Outils d'exécution shell sécurisée via Docker.

Permet aux agents d'exécuter du code et des commandes dans un conteneur
Docker isolé, empêchant tout accès non autorisé au système hôte.
Inclut un parseur d'erreurs pour la boucle de feedback.
"""

from __future__ import annotations

import re
import sys
from typing import Any

from loguru import logger
from pydantic import BaseModel, Field

from src.backend.core.config import settings


# ---------------------------------------------------------------------------
# Modèles de données
# ---------------------------------------------------------------------------


class ShellResult(BaseModel):
    """Résultat d'une exécution shell dans Docker."""

    exit_code: int = Field(..., description="Code de sortie du processus")
    stdout: str = Field(default="", description="Sortie standard")
    stderr: str = Field(default="", description="Sortie d'erreur")
    timed_out: bool = Field(default=False, description="True si le timeout a été atteint")


class ParsedError(BaseModel):
    """Erreur parsée et structurée pour la boucle de feedback."""

    error_type: str = Field(default="unknown", description="Type d'erreur détecté")
    message: str = Field(default="", description="Message d'erreur principal")
    file: str = Field(default="", description="Fichier concerné (si applicable)")
    line: int = Field(default=0, description="Numéro de ligne (si applicable)")
    suggestion: str = Field(default="", description="Suggestion de correction automatique")


# ---------------------------------------------------------------------------
# Exécution Docker
# ---------------------------------------------------------------------------


class DockerShell:
    """Exécuteur de commandes shell isolé dans Docker.

    Fournit un environnement sandboxé pour l'exécution de code
    et de commandes, avec timeout et gestion d'erreurs.
    """

    def __init__(self) -> None:
        """Initialise le client Docker."""
        self._client: Any = None
        self._image = settings.docker_image
        self._timeout = settings.docker_timeout_seconds

    def _get_client(self) -> Any:
        """Retourne le client Docker, en le créant si nécessaire.

        Returns:
            Instance du client Docker.

        Raises:
            RuntimeError: Si Docker n'est pas disponible.
        """
        if self._client is not None:
            return self._client

        try:
            import docker

            self._client = docker.from_env()
            # Vérifier que Docker est accessible
            self._client.ping()
            logger.info("Docker connecté avec succès.")
            return self._client
        except ImportError:
            logger.error(
                "Le package 'docker' n'est pas installé. "
                "Exécutez : pip install docker"
            )
            raise RuntimeError("Package docker manquant")
        except Exception as exc:
            logger.error(f"Docker non disponible : {exc}")
            raise RuntimeError(
                f"Docker n'est pas démarré ou accessible : {exc}"
            )

    async def execute(
        self,
        command: str,
        working_dir: str = "/workspace",
        timeout: int | None = None,
    ) -> ShellResult:
        """Exécute une commande dans un conteneur Docker isolé.

        Args:
            command: La commande shell à exécuter.
            working_dir: Répertoire de travail dans le conteneur.
            timeout: Timeout en secondes (utilise la config par défaut si None).

        Returns:
            Résultat de l'exécution avec stdout, stderr et code de sortie.
        """
        effective_timeout = timeout or self._timeout

        logger.info(f"🐳 Docker exec : {command[:100]}...")

        try:
            client = self._get_client()

            container = client.containers.run(
                image=self._image,
                command=["bash", "-c", command],
                working_dir=working_dir,
                detach=True,
                mem_limit="512m",      # Limite mémoire du conteneur
                cpu_period=100000,
                cpu_quota=50000,        # 50% CPU max
                network_mode="none",    # Pas d'accès réseau par défaut
                remove=False,
            )

            # Attendre la fin avec timeout
            try:
                result = container.wait(timeout=effective_timeout)
                exit_code = result.get("StatusCode", -1)
                timed_out = False
            except Exception:
                logger.warning(f"Timeout Docker ({effective_timeout}s) — arrêt forcé")
                container.kill()
                exit_code = -1
                timed_out = True

            # Récupérer les logs
            stdout = container.logs(stdout=True, stderr=False).decode("utf-8", errors="replace")
            stderr = container.logs(stdout=False, stderr=True).decode("utf-8", errors="replace")

            # Nettoyer le conteneur
            try:
                container.remove(force=True)
            except Exception:
                pass

            result = ShellResult(
                exit_code=exit_code,
                stdout=stdout[:10000],  # Limiter la taille
                stderr=stderr[:10000],
                timed_out=timed_out,
            )

            log_level = "success" if exit_code == 0 else "warning"
            getattr(logger, log_level)(
                f"Docker terminé (code={exit_code}, timeout={timed_out})"
            )

            return result

        except RuntimeError:
            raise
        except Exception as exc:
            logger.error(f"Erreur Docker : {exc}")
            return ShellResult(
                exit_code=-1,
                stderr=f"Erreur Docker interne : {exc}",
                timed_out=False,
            )

    async def execute_python(self, code: str) -> ShellResult:
        """Exécute du code Python dans un conteneur Docker.

        Raccourci qui encapsule le code dans une commande python -c.

        Args:
            code: Code Python à exécuter.

        Returns:
            Résultat de l'exécution.
        """
        # Échapper les guillemets pour le passage en ligne de commande
        escaped_code = code.replace("'", "'\\''")
        command = f"python3 -c '{escaped_code}'"
        return await self.execute(command)


# ---------------------------------------------------------------------------
# Parseur d'erreurs
# ---------------------------------------------------------------------------


class ErrorParser:
    """Analyse les sorties d'erreur pour alimenter la boucle de feedback.

    Détecte les patterns d'erreurs courants (Python, compilation, etc.)
    et les structure pour que les agents puissent les corriger.
    """

    # Patterns d'erreurs Python
    _PYTHON_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
        (
            "syntax_error",
            re.compile(
                r'File "(?P<file>.+)", line (?P<line>\d+).*\n\s*.*\n\s*SyntaxError:\s*(?P<msg>.+)',
                re.MULTILINE,
            ),
        ),
        (
            "name_error",
            re.compile(
                r'File "(?P<file>.+)", line (?P<line>\d+).*\nNameError:\s*(?P<msg>.+)',
                re.MULTILINE,
            ),
        ),
        (
            "type_error",
            re.compile(
                r'File "(?P<file>.+)", line (?P<line>\d+).*\nTypeError:\s*(?P<msg>.+)',
                re.MULTILINE,
            ),
        ),
        (
            "import_error",
            re.compile(
                r"(?:ImportError|ModuleNotFoundError):\s*(?P<msg>.+)",
                re.MULTILINE,
            ),
        ),
        (
            "traceback",
            re.compile(
                r'File "(?P<file>.+)", line (?P<line>\d+), in (?P<func>.+)\n\s*(?P<msg>.+)',
                re.MULTILINE,
            ),
        ),
    ]

    @classmethod
    def parse(cls, stderr: str) -> list[ParsedError]:
        """Parse une sortie d'erreur et retourne des erreurs structurées.

        Args:
            stderr: Sortie d'erreur brute.

        Returns:
            Liste d'erreurs parsées et structurées.
        """
        if not stderr.strip():
            return []

        errors: list[ParsedError] = []

        for error_type, pattern in cls._PYTHON_PATTERNS:
            for match in pattern.finditer(stderr):
                groups = match.groupdict()
                errors.append(
                    ParsedError(
                        error_type=error_type,
                        message=groups.get("msg", "").strip(),
                        file=groups.get("file", ""),
                        line=int(groups.get("line", 0)),
                    )
                )

        # Si aucun pattern ne matche, créer une erreur générique
        if not errors and stderr.strip():
            errors.append(
                ParsedError(
                    error_type="generic",
                    message=stderr.strip()[:500],
                )
            )

        logger.debug(f"ErrorParser : {len(errors)} erreur(s) détectée(s)")
        return errors

    @classmethod
    def format_for_agent(cls, errors: list[ParsedError]) -> str:
        """Formate les erreurs en texte lisible pour l'agent.

        Args:
            errors: Liste d'erreurs parsées.

        Returns:
            Texte formaté décrivant les erreurs.
        """
        if not errors:
            return "Aucune erreur détectée."

        lines: list[str] = ["Erreurs détectées :"]
        for i, err in enumerate(errors, 1):
            location = ""
            if err.file:
                location = f" dans {err.file}"
                if err.line:
                    location += f" (ligne {err.line})"
            lines.append(f"  {i}. [{err.error_type}]{location} : {err.message}")

        return "\n".join(lines)
