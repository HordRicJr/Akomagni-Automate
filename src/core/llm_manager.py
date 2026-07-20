"""
Gestionnaire de modèles LLM (llama-cpp-python).

Garantit qu'un seul modèle GGUF est chargé en mémoire à tout instant.
Implémente le pattern Singleton avec chargement/déchargement explicite
pour respecter la contrainte de 16 Go de RAM.
"""

from __future__ import annotations

import asyncio
import gc
import threading
import time
from typing import Any

from loguru import logger
from pydantic import BaseModel, Field

from src.core.config import ModelSpec, settings


# ---------------------------------------------------------------------------
# Modèles de données
# ---------------------------------------------------------------------------


class LLMResponse(BaseModel):
    """Réponse structurée du LLM."""

    text: str = Field(..., description="Texte généré par le modèle")
    model_name: str = Field(..., description="Nom du modèle utilisé")
    tokens_used: int = Field(default=0, description="Nombre de tokens consommés")
    generation_time_s: float = Field(default=0.0, description="Temps de génération en secondes")


# ---------------------------------------------------------------------------
# LLM Manager — Singleton thread-safe
# ---------------------------------------------------------------------------


class LLMManager:
    """Gestionnaire centralisé des modèles LLM.

    Responsabilités :
    - Charger un modèle GGUF en mémoire via llama-cpp-python.
    - Décharger explicitement le modèle précédent avant d'en charger un nouveau.
    - Fournir une interface unifiée pour la génération de texte.
    - Garantir un accès thread-safe au modèle actif.

    CONTRAINTE CRITIQUE : Un seul modèle en mémoire à la fois (RAM ≤ 16 Go).
    """

    _instance: LLMManager | None = None
    _lock: threading.Lock = threading.Lock()

    def __new__(cls) -> LLMManager:
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._initialized = False
        return cls._instance

    def __init__(self) -> None:
        """Initialise le gestionnaire (sans charger de modèle)."""
        if self._initialized:  # type: ignore[has-type]
            return

        self._model: Any = None  # Instance Llama (llama_cpp.Llama)
        self._current_spec: ModelSpec | None = None
        self._model_lock: threading.Lock = threading.Lock()
        self.stop_requested: bool = False
        self._initialized = True
        logger.info("LLMManager initialisé (aucun modèle chargé)")

    @property
    def current_model_role(self) -> str | None:
        """Retourne le rôle du modèle actuellement chargé, ou None."""
        return self._current_spec.role if self._current_spec else None

    @property
    def is_loaded(self) -> bool:
        """Vérifie si un modèle est actuellement chargé en mémoire."""
        return self._model is not None

    def _find_model_spec(self, role: str) -> ModelSpec:
        """Trouve la spécification d'un modèle par son rôle.

        Args:
            role: Le rôle fonctionnel recherché ('coder', 'general', 'reasoning').

        Returns:
            La spécification du modèle correspondant.

        Raises:
            ValueError: Si aucun modèle ne correspond au rôle demandé.
        """
        for spec in settings.available_models:
            if spec.role == role:
                return spec
        available = [s.role for s in settings.available_models]
        raise ValueError(
            f"Aucun modèle avec le rôle '{role}'. Disponibles : {available}"
        )

    async def unload(self) -> None:
        """Décharge le modèle actuellement en mémoire.

        Libère explicitement la mémoire RAM/VRAM et force le garbage
        collector pour une récupération immédiate.
        """
        with self._model_lock:
            if self._model is None:
                logger.debug("Aucun modèle à décharger.")
                return

            role = self._current_spec.role if self._current_spec else "unknown"
            logger.info(f"⏏ Déchargement du modèle [{role}]...")

            try:
                # Libérer l'objet Llama
                del self._model
                self._model = None
                self._current_spec = None

                # Forcer le garbage collector
                await asyncio.to_thread(gc.collect)

                logger.success(f"✓ Modèle [{role}] déchargé. Mémoire libérée.")
            except Exception as exc:
                logger.error(f"Erreur lors du déchargement du modèle : {exc}")
                self._model = None
                self._current_spec = None

    async def load(self, role: str) -> None:
        """Charge un modèle GGUF en mémoire par son rôle.

        Si un autre modèle est déjà chargé, il est automatiquement
        déchargé en premier (contrainte RAM).

        Args:
            role: Le rôle du modèle à charger ('coder', 'general', 'reasoning').

        Raises:
            FileNotFoundError: Si le fichier GGUF n'est pas trouvé.
            RuntimeError: Si le chargement échoue.
        """
        spec = self._find_model_spec(role)

        # Si le modèle demandé est déjà chargé, ne rien faire
        if self._current_spec and self._current_spec.role == role and self._model:
            logger.debug(f"Modèle [{role}] déjà chargé, aucune action requise.")
            return

        # Décharger le modèle actuel s'il y en a un
        if self._model is not None:
            await self.unload()

        # Vérifier que le fichier existe
        model_path = settings.models_dir / spec.filename
        if not model_path.exists():
            raise FileNotFoundError(
                f"Fichier GGUF introuvable : {model_path}. "
                f"Exécutez d'abord : python -m scripts.setup_models"
            )

        # Charger le modèle
        with self._model_lock:
            logger.info(
                f"📦 Chargement du modèle [{role}] : {spec.filename} "
                f"(contexte={spec.context_length}, gpu_layers={spec.gpu_layers})..."
            )
            start_time = time.monotonic()

            try:
                from llama_cpp import Llama

                def _instantiate_model():
                    return Llama(
                        model_path=str(model_path),
                        n_ctx=spec.context_length,
                        n_gpu_layers=spec.gpu_layers,
                        verbose=False,
                        n_threads=4,  # Optimisé pour la plupart des CPU modernes
                    )

                self._model = await asyncio.to_thread(_instantiate_model)
                self._current_spec = spec

                elapsed = time.monotonic() - start_time
                logger.success(
                    f"✓ Modèle [{role}] chargé en {elapsed:.1f}s"
                )
            except ImportError:
                logger.error(
                    "llama-cpp-python n'est pas installé. "
                    "Exécutez : pip install llama-cpp-python"
                )
                raise RuntimeError("llama-cpp-python non disponible")
            except Exception as exc:
                logger.error(f"Erreur lors du chargement du modèle [{role}] : {exc}")
                self._model = None
                self._current_spec = None
                raise RuntimeError(f"Impossible de charger le modèle [{role}] : {exc}")

    def _generate_and_queue(
        self,
        messages: list[dict[str, str]],
        max_tokens: int,
        temperature: float,
        stop: list[str],
        queue: asyncio.Queue,
        loop: asyncio.AbstractEventLoop,
        response_format: dict[str, str] | None = None,
    ) -> tuple[str, int]:
        """Helper synchrone pour la génération qui pousse dans une Queue asyncio."""
        role = self._current_spec.role if self._current_spec else "unknown"
        print(f"\n[{role.upper()}] ", end="", flush=True)

        try:
            kwargs = {
                "messages": messages,
                "max_tokens": max_tokens,
                "temperature": temperature,
                "stop": stop,
                "stream": True,
            }
            if response_format:
                kwargs["response_format"] = response_format

            generator = self._model.create_chat_completion(**kwargs)

            generated_text = ""
            tokens_used = 0

            for chunk in generator:
                if self.stop_requested:
                    logger.warning(f"Génération interrompue par l'utilisateur.")
                    break

                if chunk and "choices" in chunk and chunk["choices"]:
                    delta = chunk["choices"][0].get("delta", {})
                    content = delta.get("content", "")
                    if content:
                        print(content, end="", flush=True)
                        # Thread-safe queue put
                        loop.call_soon_threadsafe(queue.put_nowait, content)
                        generated_text += content
                        tokens_used += 1

            print("\n", flush=True)
            return generated_text, tokens_used
        except Exception as e:
            logger.error(f"Erreur durant _generate_and_queue: {e}")
            loop.call_soon_threadsafe(queue.put_nowait, f"ERROR:{str(e)}")
            return "", 0
        finally:
            # End of stream sentinel
            loop.call_soon_threadsafe(queue.put_nowait, None)

    async def generate(
        self,
        prompt: str,
        system_prompt: str = "",
        max_tokens: int = 2048,
        temperature: float = 0.3,
        stop: list[str] | None = None,
        stream_callback: Any = None,
        response_format: dict[str, str] | None = None,
    ) -> LLMResponse:
        """Génère du texte avec le modèle actuellement chargé.

        Args:
            prompt: Le prompt utilisateur.
            system_prompt: Prompt système optionnel.
            max_tokens: Nombre maximal de tokens à générer.
            temperature: Contrôle la créativité (0.0 = déterministe, 1.0 = créatif).
            stop: Séquences d'arrêt optionnelles.

        Returns:
            Réponse structurée du modèle.

        Raises:
            RuntimeError: Si aucun modèle n'est chargé.
        """
        if self._model is None or self._current_spec is None:
            logger.info("Aucun modèle chargé. Chargement automatique du modèle 'general'.")
            await self.load("general")

        self.stop_requested = False

        with self._model_lock:
            start_time = time.monotonic()
            role = self._current_spec.role

            try:
                # Construire les messages au format ChatML
                messages: list[dict[str, str]] = []
                if system_prompt:
                    messages.append({"role": "system", "content": system_prompt})
                messages.append({"role": "user", "content": prompt})

                logger.debug(
                    f"Génération [{role}] : {len(prompt)} chars, "
                    f"max_tokens={max_tokens}, temp={temperature}"
                )

                queue = asyncio.Queue()
                loop = asyncio.get_running_loop()

                # Start the blocking generation in a separate thread
                thread_task = asyncio.create_task(
                    asyncio.to_thread(
                        self._generate_and_queue,
                        messages,
                        max_tokens,
                        temperature,
                        stop or [],
                        queue,
                        loop,
                        response_format,
                    )
                )

                # Process chunks asynchronously without blocking the event loop
                while True:
                    content = await queue.get()
                    if content is None:
                        break
                    if isinstance(content, str) and content.startswith("ERROR:"):
                        raise Exception(content)
                    if stream_callback:
                        try:
                            stream_callback(content)
                        except Exception:
                            pass

                # Wait for the thread to finish and get final stats
                generated_text, tokens_used = await thread_task

                elapsed = time.monotonic() - start_time

                response = LLMResponse(
                    text=generated_text.strip(),
                    model_name=self._current_spec.filename,
                    tokens_used=tokens_used,
                    generation_time_s=round(elapsed, 2),
                )

                logger.debug(
                    f"Génération terminée [{role}] : {tokens_used} tokens en {elapsed:.1f}s"
                )
                return response

            except Exception as exc:
                logger.error(f"Erreur lors de la génération [{role}] : {exc}")
                raise RuntimeError(f"Erreur de génération : {exc}")

