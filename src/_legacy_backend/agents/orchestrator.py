"""
Orchestrateur central du système multi-agents.

Responsabilités :
- Gérer la file d'attente des tâches (Task Queue).
- Router les tâches vers les agents appropriés.
- Coordonner le chargement/déchargement séquentiel des modèles LLM.
- Émettre des événements de progression pour l'interface utilisateur.

L'orchestrateur fonctionne en arrière-plan et traite les tâches
de manière asynchrone (FIFO).
"""

from __future__ import annotations

import asyncio
import uuid
import re
import json
import os
from pathlib import Path
from datetime import datetime, timezone
from typing import Any, Callable

from loguru import logger
from pydantic import BaseModel, Field

from src.backend.agents.base import AgentResult, BaseAgent
from src.backend.core.config import settings
from src.backend.core.llm_manager import LLMManager
from src.backend.memory.state import StateMemory, TaskRecord, TaskStatus
from src.backend.memory.vector import VectorMemory
from src.utils.paths import Paths


# ---------------------------------------------------------------------------
# Modèles de données API
# ---------------------------------------------------------------------------


class TaskSubmission(BaseModel):
    """Requête de soumission d'une tâche par l'utilisateur."""

    prompt: str = Field(..., min_length=1, description="La requête de l'utilisateur")
    use_rag: bool = Field(default=False, description="Utiliser la base de connaissances experte")
    mode: str = Field(default="agent", description="Mode d'utilisation (ask, edit, agent)")
    workspace_dir: str = Field(default="", description="Chemin du projet cible")


class TaskResponse(BaseModel):
    """Réponse retournée après soumission d'une tâche."""

    task_id: str
    status: str
    message: str


class ProgressEvent(BaseModel):
    """Événement de progression envoyé à l'UI."""

    task_id: str
    agent_name: str = ""
    action: str = ""
    message: str = ""
    progress: float = Field(default=0.0, ge=0.0, le=1.0, description="0.0 à 1.0")
    is_final: bool = False

# ---------------------------------------------------------------------------
# Utilitaires de post-processing
# ---------------------------------------------------------------------------

def extract_code_blocks(text: str) -> list[tuple[str, str]]:
    """Extrait les blocs de code markdown de la réponse.
    Retourne une liste de tuples (filepath, contenu).
    """
    pattern = r"###\s+([^\n]+)\n```(?:\w+)?\n(.*?)```"
    matches = re.findall(pattern, text, flags=re.DOTALL)
    blocks = []
    for filepath, content in matches:
        blocks.append((filepath.strip(), content.strip()))
    return blocks


def extract_target_stack(planner_json: str) -> str:
    """Extrait le champ 'stack' de la réponse JSON du Planner.

    Args:
        planner_json: Réponse brute du PlannerAgent.

    Returns:
        Nom de la stack technologique, ou 'générique' si absent.
    """
    try:
        data = json.loads(planner_json)
        return str(data.get("stack", "générique")).strip()
    except Exception:
        # Tentative de recherche par regex si le JSON est incomplet
        match = re.search(r'"stack"\s*:\s*"([^"]+)"', planner_json)
        if match:
            return match.group(1)
        return "générique"

def save_code_files(blocks: list[tuple[str, str]], workspace_dir: Path) -> dict[str, int]:
    """Sauvegarde les blocs extraits sur le disque avec enforcement sandbox.

    Chaque chemin est validé pour s'assurer qu'il reste dans `workspace_dir`.
    Tout chemin tentant une évasion (../../src/) est rejeté.

    Le dictionnaire retourné associe le nom du fichier au nombre de lignes.
    """
    stats = {}

    for filepath, content in blocks:
        # --- SANDBOX ENFORCEMENT ---
        safe_path = Paths.resolve_safe_path(workspace_dir, filepath)
        if safe_path is None:
            logger.error(
                f"[SANDBOX] Chemin rejeté — tentative d'évasion hors du workspace : '{filepath}'"
            )
            continue

        try:
            safe_path.parent.mkdir(parents=True, exist_ok=True)
            with open(safe_path, "w", encoding="utf-8") as f:
                f.write(content)

            lines = len(content.split("\n"))
            stats[filepath] = lines
            logger.debug(f"[SANDBOX] Fichier écrit : {safe_path}")
        except Exception as exc:
            logger.error(f"Erreur écriture fichier {filepath}: {exc}")

    return stats


# ---------------------------------------------------------------------------
# Agents spécialisés concrets
# ---------------------------------------------------------------------------


class PlannerAgent(BaseAgent):
    """Agent planificateur — décompose les tâches complexes en sous-étapes.

    Retourne un JSON STRICT avec :
    - arborescence : liste des fichiers à créer
    - etapes       : liste des étapes fonctionnelles
    - stack        : technologie cible déduite (React, Python, Node, etc.)
    """

    _SYSTEM_PROMPT = (
        "Tu es un architecte logiciel abstrait. Tu ne codes pas. "
        "Tu analyses la demande et tu génères UNIQUEMENT un objet JSON avec cette structure EXACTE et rien d'autre :\n"
        "{\n"
        "  \"arborescence\": [\"dossier/fichier.ext\", \"autre/fichier.ext\"],\n"
        "  \"etapes\": [\"Etape 1: description fonctionnelle\", \"Etape 2: ...\"],\n"
        "  \"stack\": \"React|Python|Node|Vue|Django|FastAPI|autre\"\n"
        "}\n"
        "Règles absolues :\n"
        "- Aucun bloc de code dans ta réponse.\n"
        "- Aucune balise HTML.\n"
        "- Aucun fichier lié à une architecture d'IA ou de système multi-agents "
        "(interdit : planner.py, coder.py, reviewer.py, orchestrator.py, task_manager.py).\n"
        "- La clé 'stack' doit être un mot unique identifiant la technologie principale."
    )

    def __init__(self) -> None:
        super().__init__(
            name="planner",
            role="Planification",
            model_role="general",
            system_prompt=self._SYSTEM_PROMPT,
        )

    async def _execute(
        self, task_id: str, prompt: str, context: str, stream_callback: Any = None
    ) -> AgentResult:
        """Décompose la tâche en plan d'action structuré (JSON)."""
        try:
            response = await self._call_llm(
                prompt=prompt,
                max_tokens=1024,
                temperature=0.1,  # Plus déterministe pour la structure JSON
                stream_callback=stream_callback,
                response_format={"type": "json_object"},
            )
            return AgentResult(
                success=bool(response.text.strip()),
                output=response.text,
                data={"plan": response.text},
            )
        except Exception as exc:
            return AgentResult(success=False, error=str(exc))


class CoderAgent(BaseAgent):
    """Agent codeur — génère et corrige du code.

    La stack technologique cible est injectée dynamiquement via
    set_target_stack() après la phase de planification.
    """

    _BASE_SYSTEM_PROMPT = (
        "Tu es le Développeur. Stack cible : {stack}.\n"
        "Tu travailles EXCLUSIVEMENT dans le dossier de travail fourni. "
        "Tu es limité à ce dossier de travail. "
        "Ne génère AUCUN fichier lié à Akomagni Automate ou au système d'agents "
        "(interdit : planner.py, coder.py, reviewer.py, orchestrator.py).\n"
        "Tu dois générer TOUS les fichiers standards nécessaires pour la stack {stack} "
        "(ex: package.json et index.js pour Node, requirements.txt pour Python).\n\n"
        "Pour créer un nouveau fichier, utilise ce format COMPLET :\n"
        "### nom_du_fichier.ext\n```\n...code complet...\n```\n"
        "Pour MODIFIER un fichier existant, utilise le format DIFF :\n"
        "### nom_du_fichier.ext\n"
        "<<<<\n"
        "le code original exact à remplacer (avec indentation)\n"
        "====\n"
        "le nouveau code qui remplace l'ancien\n"
        ">>>>\n"
        "N'utilise le format complet que si tu crées le fichier de zéro."
    )

    def __init__(self) -> None:
        super().__init__(
            name="coder",
            role="Codage",
            model_role="coder",
            system_prompt=self._BASE_SYSTEM_PROMPT.format(stack="générique"),
        )

    def set_target_stack(self, stack: str) -> None:
        """Injecte dynamiquement la stack technologique dans le system prompt.

        Appelé par l'Orchestrateur après que le Planner a identifié la stack.

        Args:
            stack: Nom de la technologie cible (ex: 'React', 'Python', 'Node').
        """
        self.system_prompt = self._BASE_SYSTEM_PROMPT.format(stack=stack)
        logger.info(f"[coder] Stack injectée : {stack}")

    async def _execute(
        self, task_id: str, prompt: str, context: str, stream_callback: Any = None
    ) -> AgentResult:
        """Génère du code basé sur le prompt."""
        try:
            response = await self._call_llm(
                prompt=context,
                max_tokens=3000,
                temperature=0.2,
                stream_callback=stream_callback,
            )
            return AgentResult(
                success=bool(response.text.strip()),
                output=response.text,
                data={"code": response.text},
            )
        except Exception as exc:
            return AgentResult(success=False, error=str(exc))


class ReviewerAgent(BaseAgent):
    """Agent de revue — analyse et évalue le code ou les résultats.

    La stack technologique cible est injectée dynamiquement via
    set_target_stack() après la phase de planification.
    """

    _BASE_SYSTEM_PROMPT = (
        "Tu es un expert en revue de code. Stack évaluée : {stack}.\n"
        "Tu travailles EXCLUSIVEMENT dans le dossier de travail fourni. "
        "Ne valide JAMAIS un fichier lié à Akomagni Automate ou au système d'agents.\n"
        "Analyse le code fourni et identifie : bugs, failles de sécurité, "
        "problèmes de performance, et violations de bonnes pratiques de la stack {stack}.\n"
        "Tu DOIS retourner ton résultat au format JSON avec cette structure exacte :\n"
        "{\n"
        "  \"approved\": true,\n"
        "  \"score\": 85,\n"
        "  \"metrics\": {\"performance\": 90, \"security\": 80, \"architecture\": 85},\n"
        "  \"remarks\": \"ton avis global\",\n"
        "  \"issues\": [\"problème 1\", \"problème 2\"]\n"
        "}"
    )

    def __init__(self) -> None:
        super().__init__(
            name="reviewer",
            role="Raisonnement",
            model_role="reasoning",
            system_prompt=self._BASE_SYSTEM_PROMPT.format(stack="générique"),
        )

    def set_target_stack(self, stack: str) -> None:
        """Injecte dynamiquement la stack technologique dans le system prompt.

        Args:
            stack: Nom de la technologie cible (ex: 'React', 'Python', 'Node').
        """
        self.system_prompt = self._BASE_SYSTEM_PROMPT.format(stack=stack)
        logger.info(f"[reviewer] Stack injectée : {stack}")

    async def _execute(
        self, task_id: str, prompt: str, context: str, stream_callback: Any = None
    ) -> AgentResult:
        """Analyse le code ou les résultats."""
        try:
            response = await self._call_llm(
                prompt=context,
                max_tokens=2048,
                temperature=0.1,
                stream_callback=stream_callback,
                response_format={"type": "json_object"},
            )
            import json
            try:
                data = json.loads(response.text)
                approved = data.get("approved", False)
            except Exception:
                approved = "APPROUVÉ" in response.text.upper() or '"approved": true' in response.text.lower()
                data = {"approved": approved, "raw": response.text}

            return AgentResult(
                success=True,
                output=response.text,
                data=data,
            )
        except Exception as exc:
            return AgentResult(success=False, error=str(exc))


# ---------------------------------------------------------------------------
# Orchestrateur
# ---------------------------------------------------------------------------


class Orchestrator:
    """Orchestrateur central du système multi-agents.

    Gère la file d'attente des tâches et coordonne les agents
    pour un traitement séquentiel et fiable.

    L'orchestrateur utilise un callback `on_progress` pour envoyer
    les événements de progression à l'interface utilisateur.
    """

    def __init__(
        self,
        on_progress: Callable[[ProgressEvent], None] | None = None,
    ) -> None:
        """Initialise l'orchestrateur.

        Args:
            on_progress: Callback appelé à chaque événement de progression.
        """
        self._state = StateMemory()
        self._vector = VectorMemory()
        self._llm = LLMManager()

        # Agents
        self._agents: dict[str, BaseAgent] = {
            "planner": PlannerAgent(),
            "coder": CoderAgent(),
            "reviewer": ReviewerAgent(),
        }

        # File d'attente
        self._task_queue: asyncio.Queue[str] = asyncio.Queue()
        self._is_processing: bool = False
        self._task_modes: dict[str, str] = {}  # Stocke le mode (ask, edit, agent) par tâche
        self._task_workspaces: dict[str, str] = {}  # Stocke le workspace par tâche
        self._on_progress = on_progress

        logger.info(
            f"Orchestrateur initialisé — Agents : {list(self._agents.keys())}"
        )

    def _emit(self, event: ProgressEvent) -> None:
        """Émet un événement de progression.

        Args:
            event: L'événement à émettre.
        """
        if self._on_progress:
            try:
                self._on_progress(event)
            except Exception as exc:
                logger.error(f"Erreur dans le callback de progression : {exc}")

        if event.action != "stream_chunk":
            logger.info(
                f"[{event.agent_name or 'orchestrator'}] {event.message}"
            )

    async def submit_task(self, submission: TaskSubmission) -> TaskResponse:
        """Soumet une nouvelle tâche à la file d'attente.

        Args:
            submission: La requête utilisateur.

        Returns:
            Réponse contenant l'ID de la tâche créée.
        """
        task_id = f"task_{uuid.uuid4().hex[:12]}"

        task = TaskRecord(
            task_id=task_id,
            user_prompt=submission.prompt,
            status=TaskStatus.PENDING,
        )
        self._state.create_task(task)

        await self._task_queue.put(task_id)

        self._emit(
            ProgressEvent(
                task_id=task_id,
                message=f"Tâche soumise : {submission.prompt[:80]}...",
                progress=0.0,
            )
        )

        self._task_modes[task_id] = submission.mode
        self._task_workspaces[task_id] = submission.workspace_dir
        logger.info(f"Tâche soumise : {task_id} (Mode: {submission.mode}, Workspace: {submission.workspace_dir})")

        # Lancer le traitement si pas déjà en cours
        if not self._is_processing:
            asyncio.create_task(self._process_queue())

        return TaskResponse(
            task_id=task_id,
            status=TaskStatus.PENDING.value,
            message="Tâche ajoutée à la file d'attente.",
        )

    async def _process_queue(self) -> None:
        """Boucle de traitement de la file d'attente (FIFO).

        Traite les tâches une par une de manière séquentielle
        pour respecter la contrainte de mémoire (un seul modèle à la fois).
        """
        if self._is_processing:
            return

        self._is_processing = True
        logger.info("⚙ Démarrage du traitement de la file d'attente...")

        try:
            while not self._task_queue.empty():
                task_id = await self._task_queue.get()
                await self._process_task(task_id)
                self._task_queue.task_done()

        except Exception as exc:
            logger.error(f"Erreur dans la boucle de traitement : {exc}")
        finally:
            self._is_processing = False
            logger.info("⚙ File d'attente vide — traitement terminé.")

    async def _process_task(self, task_id: str) -> None:
        """Traite une tâche individuelle à travers le pipeline d'agents.

        Pipeline par défaut :
        1. Planner → décompose la tâche.
        2. Coder → génère le code.
        3. Reviewer → vérifie la qualité.

        Args:
            task_id: L'identifiant de la tâche à traiter.
        """
        task = self._state.get_task(task_id)
        if not task:
            logger.error(f"Tâche introuvable : {task_id}")
            return

        self._state.update_task(task_id, status=TaskStatus.IN_PROGRESS)
        prompt = task.user_prompt

        self._emit(
            ProgressEvent(
                task_id=task_id,
                message=f"▶ Traitement démarré : {prompt[:60]}...",
                progress=0.05,
            )
        )

        # ---- Pipeline d'agents ----
        planner = self._agents.get("planner")
        coder = self._agents.get("coder")
        reviewer = self._agents.get("reviewer")

        if not planner or not coder or not reviewer:
            logger.error("Agents manquants dans l'orchestrateur.")
            return

        final_output_parts: list[str] = []
        target_ws = self._task_workspaces.get(task_id, "")
        if target_ws:
            workspace_dir = Path(target_ws)
        else:
            # Toujours écrire dans workspace_target/<task_id> — jamais dans src/
            workspace_dir = Paths.task_workspace(task_id)

        # 1. PLANNER
        self._state.update_task(task_id, current_agent="planner")
        self._emit(ProgressEvent(task_id=task_id, agent_name="Planification", action="Planification de la tâche", message="🤖 [PLANIFICATION] Planification...", progress=0.15))
        
        def stream_planner(token: str):
            self._emit(ProgressEvent(task_id=task_id, agent_name="Planification", action="stream_chunk", message=json.dumps({"type": "stream_chunk", "agent": "Planification", "content": token}), progress=0.2))

        try:
            from src.backend.tools.workspace_analyzer import WorkspaceAnalyzer
            import json
            
            # Utiliser le workspace cible s'il est défini, sinon le dossier courant
            target_ws = self._task_workspaces.get(task_id, "")
            if not target_ws:
                target_ws = str(Path.cwd())
                
            analyzer = WorkspaceAnalyzer(target_ws)
            project_context = analyzer.analyze()
            ws_ctx_str = json.dumps(project_context, indent=2, ensure_ascii=False)
            
            mode = self._task_modes.get(task_id, "agent")
            mode_instruction = ""
            if mode == "ask":
                mode_instruction = "IMPORTANT: L'utilisateur est en mode 'Ask'. Ne propose aucune modification de fichier. Contente-toi de répondre à ses questions."
            elif mode == "edit":
                mode_instruction = "IMPORTANT: L'utilisateur est en mode 'Edit'. Limite tes propositions à des modifications ultra ciblées (diffs) sans réécrire l'architecture."
                
            planner_prompt = f"[CONTEXTE DU PROJET LOCAL]\n{ws_ctx_str}\n\n[MODE D'UTILISATION]\n{mode_instruction}\n\nDécompose cet objectif en étapes logiques, sans mentionner de code : {prompt}"
        except Exception as e:
            logger.error(f"Erreur lors de l'analyse du projet : {e}")
            planner_prompt = f"Décompose cet objectif en étapes logiques, sans mentionner de code : {prompt}"
            
        planner_result = await planner.run(task_id=task_id, prompt=planner_prompt, stream_callback=stream_planner)
        if not planner_result.success:
            self._emit(ProgressEvent(task_id=task_id, agent_name="Planification", action="ÉCHEC", message=f"🔴 [PLANIFICATION] ÉCHEC : {planner_result.error[:100]}", progress=0.15, is_final=True))
            self._state.update_task(task_id, status=TaskStatus.FAILED, error_log=planner_result.error)
            return

        self._emit(ProgressEvent(task_id=task_id, agent_name="Planification", action="Terminé", message="✓ [PLANIFICATION] Terminé avec succès.", progress=0.3))
        
        # Nettoyage de la sortie du Planner
        clean_plan = planner_result.output
        try:
            match = re.search(r'\{.*\}', clean_plan, re.DOTALL)
            if match:
                clean_plan = match.group(0)
        except Exception:
            pass

        self._emit(ProgressEvent(task_id=task_id, agent_name="Planification", action="Plan produit", message=clean_plan, progress=0.3))
        final_output_parts.append(f"=== PLANIFICATION ===\n{clean_plan}")

        accumulated_context = f"[PLAN D'ACTION]\n{clean_plan}\n\n[INSTRUCTION ORIGINALE]\n{prompt}"

        # --- INJECTION DE STACK TECHNOLOGIQUE ---
        target_stack = extract_target_stack(planner_result.output)
        logger.info(f"[orchestrateur] Stack détectée par le Planner : '{target_stack}'")
        self._emit(ProgressEvent(
            task_id=task_id,
            agent_name="Planification",
            action="Stack détectée",
            message=f"Stack cible : {target_stack}",
            progress=0.32,
        ))

        # Injecter la stack dans Coder et Reviewer
        coder = self._agents.get("coder")
        reviewer = self._agents.get("reviewer")
        if isinstance(coder, CoderAgent):
            coder.set_target_stack(target_stack)
        if isinstance(reviewer, ReviewerAgent):
            reviewer.set_target_stack(target_stack)

        # 2. BOUCLE CODER <-> REVIEWER
        max_loops = 3
        loop_count = 0
        approved = False

        while loop_count < max_loops:
            loop_count += 1
            
            # CODER
            self._state.update_task(task_id, current_agent="coder")
            self._emit(ProgressEvent(task_id=task_id, agent_name="Codage", action="Génération du code", message=f"🤖 [CODAGE] Génération (itération {loop_count})...", progress=0.4))
            
            coder_context = f"[PLAN D'ACTION]\n{planner_result.output}"
            try:
                from src.backend.core.rag_manager import RAGManager
                rag = RAGManager()
                # On tente silencieusement le RAG, si vide ça n'impacte pas.
                snippets = await asyncio.to_thread(rag.search_knowledge, prompt, 3)
                if snippets:
                    rag_ctx = "=== RÈGLES ET BONNES PRATIQUES DE MON PROJET ===\n" + "\n".join(snippets) + "\nApplique strictement ces modèles et règles pour écrire ton code."
                    coder_context += f"\n\n{rag_ctx}"
                    
                    # UI RAG Transparent : Envoyer les sources trouvées directement dans le chat
                    sources_str = "\n".join([f"- {s.split('\n')[0]}" for s in snippets])
                    rag_ui_msg = f"> **📚 Sources consultées (RAG)** :\n> {sources_str}\n\n"
                    self._emit(ProgressEvent(task_id=task_id, agent_name="Codage", action="stream_chunk", message=json.dumps({"type": "stream_chunk", "agent": "Codage", "content": rag_ui_msg}), progress=0.45))
            except Exception as e:
                logger.error(f"Erreur lors de l'injection RAG : {e}")
                
            try:
                from src.backend.tools.workspace_analyzer import WorkspaceAnalyzer
                import json
                
                target_ws = self._task_workspaces.get(task_id, "")
                if not target_ws:
                    target_ws = str(Path.cwd())
                    
                analyzer = WorkspaceAnalyzer(target_ws)
                project_context = analyzer.analyze()
                coder_context += f"\n\n[CONTEXTE DU PROJET LOCAL]\n{json.dumps(project_context, indent=2, ensure_ascii=False)}"
            except Exception as e:
                pass
            
            mode = self._task_modes.get(task_id, "agent")
            if mode == "ask":
                coder_context += "\n\n[ATTENTION] Mode 'Ask'. Ne génère que du texte explicatif. AUCUN fichier ne doit être créé ni modifié."
            elif mode == "edit":
                coder_context += "\n\n[ATTENTION] Mode 'Edit'. Utilise impérativement des blocs de diffs ciblés. Ne réécris pas les fichiers entiers."
            
            coder_context += f"\n\n[INSTRUCTION ORIGINALE]\n{prompt}"
            
            if mode != "ask":
                coder_context += "\n\n[TA MISSION]\nGénère UNIQUEMENT le code requis pour accomplir le plan d'action ci-dessus. Ne répète pas le plan, ne discute pas, génère directement le code avec les balises demandées (### filepath)."
                
            if loop_count > 1:
                coder_context += f"\n\n[REMARQUES DU REVIEWER]\n{reviewer_result.output}"

            def stream_coder(token: str):
                self._emit(ProgressEvent(task_id=task_id, agent_name="Codage", action="stream_chunk", message=json.dumps({"type": "stream_chunk", "agent": "Codage", "content": token}), progress=0.5))
            
            coder_result = await coder.run(task_id=task_id, prompt=coder_context, stream_callback=stream_coder)
            
            if not coder_result.success:
                self._emit(ProgressEvent(task_id=task_id, agent_name="Codage", action="ÉCHEC", message=f"🔴 [CODAGE] ÉCHEC : {coder_result.error[:100]}", progress=0.4, is_final=True))
                self._state.update_task(task_id, status=TaskStatus.FAILED, error_log=coder_result.error)
                return
                
            # POST-PROCESSING
            from src.backend.tools.diff_parser import extract_diff_blocks, apply_diffs
            
            # 1. Nouveaux fichiers (format complet)
            blocks = extract_code_blocks(coder_result.output)
            stats = save_code_files(blocks, workspace_dir)
            
            # 2. Fichiers existants (format diff)
            diff_blocks = extract_diff_blocks(coder_result.output)
            diff_stats = apply_diffs(diff_blocks, workspace_dir)
            
            # Fusion des statistiques
            stats.update(diff_stats)
            
            msg_parts = []
            for fname, info in stats.items():
                msg_parts.append(f"Fichier {fname}: {info} lignes/statut.")
            
            if not msg_parts:
                msg_parts.append("Aucun fichier créé (pas de code markdown avec balise ### filepath trouvé).")
                
            summary_msg = "✅ " + " ".join(msg_parts)
            summary_json = json.dumps({"agent": "Codage", "action": "Fichiers créés", "message": summary_msg})
            
            # Emettre le JSON au lieu du code
            self._emit(ProgressEvent(task_id=task_id, agent_name="Codage", action="Code généré", message=summary_json, progress=0.6))
            
            # Faux positif: Si on attendait du code et qu'il n'y en a pas, c'est une erreur du Coder
            if mode != "ask" and not stats:
                self._emit(ProgressEvent(task_id=task_id, agent_name="Codage", action="Corrections requises", message="⚠️ Aucun code détecté. Relance...", progress=0.6))
                reviewer_result = AgentResult(success=True, output="ERREUR: Tu n'as généré aucun bloc de code avec le format attendu (### nom_fichier). Exécute le plan en générant le code maintenant.", data={"approved": False})
                approved = False
                continue
            
            # REVIEWER
            self._state.update_task(task_id, current_agent="reviewer")
            reviewer_context = f"[CODE GÉNÉRÉ PAR CODER]\n{coder_result.output}\n\n[INSTRUCTION ORIGINALE]\n{prompt}"
            self._emit(ProgressEvent(task_id=task_id, agent_name="Raisonnement", action="Revue du code", message=f"🤖 [RAISONNEMENT] Revue (itération {loop_count})...", progress=0.8))
            
            def stream_reviewer(token: str):
                self._emit(ProgressEvent(task_id=task_id, agent_name="Raisonnement", action="stream_chunk", message=json.dumps({"type": "stream_chunk", "agent": "Raisonnement", "content": token}), progress=0.85))

            reviewer_result = await reviewer.run(task_id=task_id, prompt=reviewer_context, stream_callback=stream_reviewer)
            if not reviewer_result.success:
                self._emit(ProgressEvent(task_id=task_id, agent_name="Raisonnement", action="ÉCHEC", message=f"🔴 [RAISONNEMENT] ÉCHEC : {reviewer_result.error[:100]}", progress=0.8, is_final=True))
                self._state.update_task(task_id, status=TaskStatus.FAILED, error_log=reviewer_result.error)
                return
                
            approved = reviewer_result.data.get("approved", False)
            if approved:
                self._emit(ProgressEvent(task_id=task_id, agent_name="Raisonnement", action="Terminé", message="✓ [RAISONNEMENT] Approuvé.", progress=0.9))
                final_output_parts.append(f"=== CODAGE (final) ===\n{coder_result.output}")
                final_output_parts.append(f"=== RAISONNEMENT ===\n{reviewer_result.output}")
                break
            else:
                self._emit(ProgressEvent(task_id=task_id, agent_name="Raisonnement", action="Corrections requises", message=f"⚠️ [RAISONNEMENT] Corrections demandées (itération {loop_count}).", progress=0.9))
                # Préparer le contexte pour la prochaine itération du Coder
                accumulated_context = (
                    f"[REMARQUES DU REVIEWER]\n{reviewer_result.output}\n\n"
                    f"[CODE PRÉCÉDENT]\n{coder_result.output}\n\n"
                    f"Corrige le code selon les remarques ci-dessus. Ne renvoie que le code corrigé complet avec les blocs markdown."
                )
                
        if not approved:
            self._emit(ProgressEvent(task_id=task_id, agent_name="orchestrator", action="Avertissement", message="⚠️ [ORCHESTRATEUR] Limite d'itérations atteinte sans approbation finale.", progress=0.95))
            final_output_parts.append(f"=== CODAGE (non approuvé) ===\n{coder_result.output}")
            if 'reviewer_result' in locals():
                final_output_parts.append(f"=== RAISONNEMENT ===\n{reviewer_result.output}")
            final_status = TaskStatus.FAILED
        else:
            final_status = TaskStatus.SUCCESS

        final_output = "\n\n".join(final_output_parts)

        self._state.update_task(
            task_id,
            status=final_status,
            result=final_output[:10000],
        )

        # Décharger le modèle pour libérer la RAM
        await self._llm.unload()

        self._emit(
            ProgressEvent(
                task_id=task_id,
                message="🎉 Tâche terminée avec succès !",
                progress=1.0,
                is_final=True,
            )
        )

    def get_task_status(self, task_id: str) -> TaskRecord | None:
        """Récupère le statut d'une tâche.

        Args:
            task_id: L'identifiant de la tâche.

        Returns:
            L'enregistrement de la tâche ou None.
        """
        return self._state.get_task(task_id)

    def get_all_tasks(self) -> list[TaskRecord]:
        """Récupère toutes les tâches.

        Returns:
            Liste de toutes les tâches.
        """
        return self._state.get_all_tasks()
