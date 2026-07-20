"""
Classe de base pour tous les agents du système.

Implémente :
- Le pattern Circuit Breaker (max 3 retries avant ECHEC).
- La consultation automatique de la mémoire vectorielle avant chaque action.
- Le logging structuré de chaque étape.
- Un contrat d'interface (méthodes abstraites) pour les agents spécialisés.
"""

from __future__ import annotations

import abc
from typing import Any

from loguru import logger
from pydantic import BaseModel, Field

from src.backend.core.config import settings
from src.backend.core.llm_manager import LLMManager, LLMResponse
from src.backend.memory.state import StateMemory, TaskStep
from src.backend.memory.vector import MemoryEntry, VectorMemory


# ---------------------------------------------------------------------------
# Modèles de données
# ---------------------------------------------------------------------------


class AgentResult(BaseModel):
    """Résultat structuré retourné par un agent après exécution."""

    success: bool = Field(..., description="Indique si l'action a réussi")
    output: str = Field(default="", description="Sortie textuelle de l'agent")
    error: str = Field(default="", description="Message d'erreur si échec")
    data: dict[str, Any] = Field(
        default_factory=dict, description="Données structurées supplémentaires"
    )


# ---------------------------------------------------------------------------
# Agent de base — Classe abstraite
# ---------------------------------------------------------------------------


class BaseAgent(abc.ABC):
    """Classe de base abstraite pour tous les agents.

    Chaque agent spécialisé (Coder, Reviewer, Researcher, etc.) doit
    hériter de cette classe et implémenter la méthode `_execute`.

    Le cycle de vie d'un agent est :
    1. Consultation de la mémoire (anti-hallucination).
    2. Exécution de l'action (implémentée par la sous-classe).
    3. Stockage du résultat en mémoire.
    4. Circuit Breaker en cas d'échec.
    """

    def __init__(
        self,
        name: str,
        role: str,
        model_role: str,
        system_prompt: str = "",
    ) -> None:
        """Initialise l'agent.

        Args:
            name: Nom unique de l'agent (ex: 'coder', 'reviewer').
            role: Description du rôle de l'agent.
            model_role: Rôle du modèle LLM à utiliser ('coder', 'general', 'reasoning').
            system_prompt: Prompt système par défaut pour cet agent.
        """
        self.name = name
        self.role = role
        self.model_role = model_role
        self.system_prompt = system_prompt

        self._llm = LLMManager()
        self._vector_memory = VectorMemory()
        self._state_memory = StateMemory()
        self._max_retries = settings.circuit_breaker_max_retries

        logger.info(f"Agent [{self.name}] initialisé (modèle: {self.model_role})")

    def _consult_memory(self, context: str) -> str:
        """Consulte la mémoire vectorielle pour les erreurs passées.

        Anti-hallucination : avant chaque action critique, l'agent
        vérifie ce qui a déjà été tenté et ce qui a échoué.

        Args:
            context: Description du contexte actuel.

        Returns:
            Résumé textuel des informations pertinentes trouvées en mémoire.
        """
        past_errors = self._vector_memory.get_past_errors(context, n_results=3)
        past_context = self._vector_memory.search(
            query=context, n_results=3, entry_type="context"
        )

        memory_summary_parts: list[str] = []

        if past_errors:
            memory_summary_parts.append("=== ERREURS PASSÉES (à éviter) ===")
            for err in past_errors:
                memory_summary_parts.append(f"- [{err.source}] {err.content[:200]}")

        if past_context:
            memory_summary_parts.append("=== CONTEXTE PERTINENT ===")
            for ctx in past_context:
                memory_summary_parts.append(f"- [{ctx.source}] {ctx.content[:200]}")

        if memory_summary_parts:
            memory_text = "\n".join(memory_summary_parts)
            logger.debug(
                f"Agent [{self.name}] — Mémoire consultée : "
                f"{len(past_errors)} erreurs, {len(past_context)} contextes"
            )
            return memory_text

        logger.debug(f"Agent [{self.name}] — Aucune mémoire pertinente trouvée.")
        return ""

    def _store_result(self, task_id: str, result: AgentResult) -> None:
        """Stocke le résultat d'une action en mémoire vectorielle.

        Args:
            task_id: L'identifiant de la tâche.
            result: Le résultat de l'agent.
        """
        entry_type = "error" if not result.success else "context"
        content = result.error if not result.success else result.output

        if content:
            self._vector_memory.add(
                MemoryEntry(
                    content=content[:2000],  # Limiter la taille
                    source=self.name,
                    task_id=task_id,
                    entry_type=entry_type,
                )
            )

    def _log_step(
        self,
        task_id: str,
        action: str,
        input_data: str = "",
        output_data: str = "",
        status: str = "started",
    ) -> TaskStep:
        """Enregistre une étape de traitement dans SQLite.

        Args:
            task_id: L'identifiant de la tâche.
            action: Description de l'action en cours.
            input_data: Données d'entrée.
            output_data: Données de sortie.
            status: Statut de l'étape.

        Returns:
            L'étape enregistrée.
        """
        step = TaskStep(
            task_id=task_id,
            agent_name=self.name,
            action=action,
            input_data=input_data[:1000],
            output_data=output_data[:2000],
            status=status,
        )
        return self._state_memory.add_step(step)

    @abc.abstractmethod
    async def _execute(
        self, task_id: str, prompt: str, context: str, stream_callback: Any = None
    ) -> AgentResult:
        """Méthode abstraite — logique métier de l'agent.

        Doit être implémentée par chaque agent spécialisé.

        Args:
            task_id: L'identifiant de la tâche.
            prompt: Le prompt ou l'instruction pour l'agent.
            context: Le contexte enrichi (mémoire + erreurs passées).

        Returns:
            Le résultat de l'exécution.
        """
        ...

    async def run(self, task_id: str, prompt: str, stream_callback: Any = None) -> AgentResult:
        """Exécute l'agent avec le pattern Circuit Breaker.

        Cycle :
        1. Charger le modèle LLM approprié.
        2. Consulter la mémoire vectorielle.
        3. Exécuter la logique métier (avec retries).
        4. Stocker le résultat en mémoire.

        Args:
            task_id: L'identifiant de la tâche.
            prompt: Le prompt utilisateur ou l'instruction.

        Returns:
            Le résultat final (succès ou échec après épuisement des retries).
        """
        logger.info(f"▶ Agent [{self.name}] démarré pour tâche {task_id}")

        # 1. Charger le modèle
        try:
            await self._llm.load(self.model_role)
        except Exception as exc:
            error_msg = f"Impossible de charger le modèle [{self.model_role}] : {exc}"
            logger.error(error_msg)
            return AgentResult(success=False, error=error_msg)

        # 2. Consulter la mémoire
        memory_context = self._consult_memory(prompt)
        enriched_context = ""
        if memory_context:
            enriched_context = (
                f"[MÉMOIRE]\n{memory_context}\n\n[INSTRUCTION]\n{prompt}"
            )
        else:
            enriched_context = prompt

        # 3. Circuit Breaker — exécuter avec retries
        last_error = ""
        for attempt in range(1, self._max_retries + 1):
            logger.info(
                f"  Agent [{self.name}] — Tentative {attempt}/{self._max_retries}"
            )

            step = self._log_step(
                task_id=task_id,
                action=f"execute_attempt_{attempt}",
                input_data=prompt[:500],
                status="in_progress",
            )

            try:
                result = await self._execute(
                    task_id=task_id,
                    prompt=prompt,
                    context=enriched_context,
                    stream_callback=stream_callback,
                )

                if result.success:
                    # Succès — stocker et retourner
                    self._store_result(task_id, result)
                    self._state_memory.update_step(
                        step.step_id,
                        output_data=result.output[:2000],
                        status="success",
                    )
                    logger.success(
                        f"  ✓ Agent [{self.name}] réussi (tentative {attempt})"
                    )
                    return result

                # Échec — enrichir le contexte avec l'erreur
                last_error = result.error
                logger.warning(
                    f"  ✗ Agent [{self.name}] échoué (tentative {attempt}) : "
                    f"{last_error[:100]}"
                )
                self._store_result(task_id, result)
                self._state_memory.update_step(
                    step.step_id,
                    output_data=result.error[:2000],
                    status="failed",
                )

                # Enrichir le contexte avec l'erreur pour la prochaine tentative
                enriched_context = (
                    f"[ERREUR PRÉCÉDENTE]\n{last_error}\n\n"
                    f"[MÉMOIRE]\n{memory_context}\n\n"
                    f"[INSTRUCTION]\nCorrige l'erreur précédente et réessaie :\n{prompt}"
                )

            except Exception as exc:
                last_error = str(exc)
                logger.error(
                    f"  ✗ Agent [{self.name}] exception (tentative {attempt}) : {exc}"
                )
                self._state_memory.update_step(
                    step.step_id,
                    output_data=str(exc)[:2000],
                    status="error",
                )

        # Circuit Breaker déclenché — ECHEC définitif
        failure_msg = (
            f"Circuit Breaker déclenché pour l'agent [{self.name}] "
            f"après {self._max_retries} tentatives. Dernière erreur : {last_error}"
        )
        logger.error(f"🔴 {failure_msg}")

        final_result = AgentResult(success=False, error=failure_msg)
        self._store_result(task_id, final_result)
        return final_result

    async def _call_llm(
        self,
        prompt: str,
        system_prompt: str | None = None,
        max_tokens: int = 2048,
        temperature: float = 0.3,
        stream_callback: Any = None,
        response_format: dict[str, str] | None = None,
    ) -> LLMResponse:
        """Appelle le LLM actuellement chargé.

        Raccourci pour les sous-classes.

        Args:
            prompt: Le prompt utilisateur.
            system_prompt: Prompt système (utilise celui de l'agent par défaut).
            max_tokens: Nombre maximal de tokens.
            temperature: Température de génération.

        Returns:
            La réponse du LLM.
        """
        return await self._llm.generate(
            prompt=prompt,
            system_prompt=system_prompt or self.system_prompt,
            max_tokens=max_tokens,
            temperature=temperature,
            stream_callback=stream_callback,
            response_format=response_format,
        )
