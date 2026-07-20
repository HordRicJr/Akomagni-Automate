"""
Orchestrateur central du système multi-agents — v2.

Nouveau pipeline conversationnel (mode Agent) :
  CONVERSATION → AWAITING_VALIDATION → CODING → REVIEWING → AWAITING_USER_DECISION
  └────────────────── CORRECTING ◄────────────────────────────────────────────────┘

Les modes Ask et Edit utilisent l'ancien pipeline séquentiel (FIFO).
"""

from __future__ import annotations

import asyncio
import uuid
import re
import json
import os
from enum import Enum
from pathlib import Path
from typing import Any, Callable

from loguru import logger
from pydantic import BaseModel, Field

from src.agents.base import AgentResult, BaseAgent
from src.core.config import settings
from src.core.llm_manager import LLMManager
from src.core.memory.state import StateMemory, TaskRecord, TaskStatus
from src.core.memory.vector import VectorMemory
from src.utils.paths import Paths


# ---------------------------------------------------------------------------
# Machine à états
# ---------------------------------------------------------------------------

class PipelineState(Enum):
    """États possibles du pipeline conversationnel."""
    IDLE = "idle"
    PLANNING_CONVERSATION = "planning_conversation"
    AWAITING_VALIDATION = "awaiting_validation"
    CODING = "coding"
    REVIEWING = "reviewing"
    AWAITING_USER_DECISION = "awaiting_user_decision"
    CORRECTING = "correcting"
    DONE = "done"
    FAILED = "failed"


# ---------------------------------------------------------------------------
# Modèles de données API
# ---------------------------------------------------------------------------

class TaskSubmission(BaseModel):
    """Requête de soumission d'une tâche par l'utilisateur."""
    prompt: str = Field(..., min_length=1, description="La requête de l'utilisateur")
    use_rag: bool = Field(default=False, description="Utiliser la base de connaissances experte")
    mode: str = Field(default="agent", description="Mode d'utilisation (ask, edit, agent)")
    workspace_dir: str = Field(default="", description="Chemin du projet cible")
    force_planning: bool = Field(
        default=False,
        description="Échappatoire manuelle (ADR-5) : force la conversation complète avec le "
        "Planner même si le triage automatique aurait routé directement vers le Coder.",
    )


class TaskResponse(BaseModel):
    """Réponse retournée après soumission d'une tâche."""
    task_id: str
    status: str
    message: str


class ProgressEvent(BaseModel):
    """Événement de progression envoyé à l'UI via WebSocket."""
    task_id: str
    agent_name: str = ""
    action: str = ""
    message: str = ""
    progress: float = Field(default=0.0, ge=0.0, le=1.0)
    is_final: bool = False
    data: dict = Field(default_factory=dict)


# ---------------------------------------------------------------------------
# Utilitaires de post-processing
# ---------------------------------------------------------------------------

def extract_code_blocks(text: str) -> list[tuple[str, str]]:
    """Extrait les blocs de code markdown (### filepath\\n```\\ncode\\n```)."""
    # Regex plus tolérante aux espaces et sauts de lignes optionnels
    pattern = r"###\s*([^\n]+)\s*\n\s*```[a-zA-Z0-9_-]*\s*\n(.*?)```"
    matches = re.findall(pattern, text, flags=re.DOTALL)
    
    # Fallback pour le cas où le modèle aurait oublié le bloc markdown ```
    if not matches:
        pattern_fallback = r"###\s*([^\n]+)\s*\n(.*?)(?=\n###|\Z)"
        matches_fallback = re.findall(pattern_fallback, text, flags=re.DOTALL)
        # On filtre les fallbacks qui sont juste des phrases courtes pour éviter les faux positifs
        return [(fp.strip(), c.strip()) for fp, c in matches_fallback if len(c.strip()) > 10]
        
    return [(fp.strip(), c.strip()) for fp, c in matches]


def extract_target_stack(planner_json: str) -> str:
    """Extrait le champ 'stack' de la réponse JSON du Planner."""
    try:
        data = json.loads(planner_json)
        return str(data.get("stack", "générique")).strip()
    except Exception:
        match = re.search(r'"stack"\s*:\s*"([^"]+)"', planner_json)
        return match.group(1) if match else "générique"


def save_code_files(
    blocks: list[tuple[str, str]],
    workspace_dir: Path,
    on_file_done: Callable[[str, int], None] | None = None,
) -> dict[str, int]:
    """Sauvegarde les blocs de code avec sandbox enforcement et callbacks.

    Args:
        blocks: Liste de (filepath, contenu).
        workspace_dir: Répertoire racine du bac à sable.
        on_file_done: Callback appelé après chaque fichier écrit (filename, lines).

    Returns:
        Dictionnaire {filepath: nb_lignes}.
    """
    stats: dict[str, int] = {}

    for filepath, content in blocks:
        # --- SANDBOX ENFORCEMENT ---
        safe_path = Paths.resolve_safe_path(workspace_dir, filepath)
        if safe_path is None:
            logger.error(f"[SANDBOX] Chemin rejeté — évasion détectée : '{filepath}'")
            continue

        try:
            safe_path.parent.mkdir(parents=True, exist_ok=True)
            with open(safe_path, "w", encoding="utf-8") as f:
                f.write(content)

            lines = len(content.split("\n"))
            stats[filepath] = lines
            logger.debug(f"[SANDBOX] Fichier écrit : {safe_path} ({lines}L)")

            if on_file_done:
                on_file_done(filepath, lines)

        except Exception as exc:
            logger.error(f"Erreur écriture {filepath}: {exc}")

    return stats


# ---------------------------------------------------------------------------
# Câblage ADR-4/ADR-5 — injection de contenu et signaux de routage (mode Agent)
# ---------------------------------------------------------------------------

def build_target_files_context(workspace_dir: Path, arborescence: list) -> str:
    """Construit le bloc CONTENU RÉEL DES FICHIERS CIBLES — ADR-4.

    N'injecte que les fichiers de l'arborescence du plan qui existent déjà sur
    disque (rien à injecter pour un fichier à créer, il n'y a rien à chercher
    dedans). Tout chemin qui échappe au sandbox ou ne se lit pas est ignoré
    silencieusement plutôt que de faire échouer toute la construction du contexte.
    """
    from src.core.applier import resolve_safe_path
    from src.domain.code_change import RelPath, UnsafeRelPathError

    sections: list[str] = []
    for rel_str in arborescence:
        try:
            rel = RelPath(str(rel_str))
            real_path = resolve_safe_path(workspace_dir, rel)
        except (UnsafeRelPathError, ValueError):
            continue
        if not real_path.is_file():
            continue
        try:
            content = real_path.read_text(encoding="utf-8", newline="")
        except OSError:
            continue
        sections.append(f"### {rel}\n{content}")

    if not sections:
        return ""
    return "[CONTENU RÉEL DES FICHIERS CIBLES]\n" + "\n\n".join(sections)


def _workspace_has_files(workspace_dir: Path) -> bool:
    """Couche 1 du triage ADR-5 : le workspace contient-il déjà du code ?"""
    if not workspace_dir.exists():
        return False
    return any(p.is_file() for p in workspace_dir.rglob("*"))


def _prompt_references_existing_symbol(prompt: str, workspace_dir: Path) -> bool:
    """Couche 2 du triage ADR-5 : le prompt cite-il un fichier qui existe réellement ?

    Signal gratuit et déterministe — on ne devine pas l'intention du texte, on
    vérifie contre l'état réel du disque.
    """
    candidates = re.findall(r"[\w./\\-]+\.[A-Za-z0-9]{1,5}", prompt)
    for candidate in candidates:
        rel = candidate.replace("\\", "/").lstrip("/")
        try:
            safe_path = Paths.resolve_safe_path(workspace_dir, rel)
        except Exception:
            safe_path = None
        if safe_path is not None and safe_path.is_file():
            return True
    return False


# ---------------------------------------------------------------------------
# PlannerAgent — dual-mode : conversation libre + génération de plan
# ---------------------------------------------------------------------------

class PlannerAgent(BaseAgent):
    """Agent planificateur dual-mode.

    - converse()      : dialogue libre pour structurer l'idée de l'user.
    - generate_plan() : génère le plan JSON structuré une fois l'idée comprise.
    - _execute()      : mode legacy Ask/Edit (plan JSON direct).
    """

    _CONVERSATION_PROMPT = (
        "Tu es un architecte logiciel expert et un assistant sympathique. "
        "Tu converses avec l'utilisateur pour comprendre son projet de développement. "
        "Pose des questions précises et pertinentes sur : le but du projet, "
        "les technologies préférées, les fonctionnalités clés, les contraintes techniques. "
        "Reformule ce que tu as compris pour valider avec l'utilisateur. "
        "Quand tu as assez d'informations pour proposer un plan de développement complet, "
        "termine EXACTEMENT ton message par le marqueur : [PLAN_READY] "
        "suivi d'un résumé en une phrase de ce que tu vas planifier. "
        "Réponds en français. Sois concis, naturel et professionnel."
    )

    _PLAN_PROMPT = (
        "Tu es un architecte logiciel abstrait. Tu ne codes pas. "
        "Basé sur la conversation ci-dessous, génère UNIQUEMENT un objet JSON valide avec cette structure EXACTE, SANS AUCUN BLOC MARKDOWN NI COMMENTAIRE AUTOUR :\n"
        "{\n"
        '  "arborescence": ["dossier/fichier.ext", "autre/fichier.ext"],\n'
        '  "etapes": ["Etape 1: description fonctionnelle", "Etape 2: ..."],\n'
        '  "stack": "React|Python|Node|Vue|Django|FastAPI|générique",\n'
        '  "summary": "Description courte du projet en une phrase"\n'
        "}\n"
        "Règles absolues :\n"
        "- NE RÉPONDS QUE LE JSON. Aucun texte avant, aucun texte après. Ne mets PAS de backticks ```json.\n"
        "- Aucun bloc de code dans ta réponse.\n"
        "- Ne propose de modifier ou créer que des fichiers qui ont du sens dans le contexte du projet cible fourni.\n"
        "- Aucun fichier lié au système d'agents lui-même (interdit : planner.py, orchestrator.py, coder.py) sauf si l'utilisateur le demande explicitement.\n"
        "- La clé 'stack' doit être un seul mot identifiant la technologie principale.\n"
        "- La clé 'summary' doit être une phrase courte décrivant le projet."
    )

    def __init__(self) -> None:
        super().__init__(
            name="planner",
            role="Planification",
            model_role="general",
            system_prompt=self._CONVERSATION_PROMPT,
        )

    async def converse(
        self, history: list[dict], stream_callback: Any = None
    ) -> AgentResult:
        """Dialogue libre avec l'user.

        Retourne data.ready=True si le marqueur [PLAN_READY] est détecté
        dans la réponse, signalant que le Planner est prêt à générer le plan.

        Args:
            history: Historique de la conversation [{role, content}, ...].
            stream_callback: Callback pour le streaming token par token.

        Returns:
            AgentResult avec output=texte nettoyé, data.ready=bool.
        """
        try:
            # Construire le prompt à partir de l'historique
            prompt_parts = []
            for msg in history:
                role = "Utilisateur" if msg["role"] == "user" else "Toi (Planner)"
                prompt_parts.append(f"{role} : {msg['content']}")
            conversation_prompt = "\n\n".join(prompt_parts)

            old_prompt = self.system_prompt
            self.system_prompt = self._CONVERSATION_PROMPT

            response = await self._call_llm(
                prompt=conversation_prompt,
                max_tokens=512,
                temperature=0.7,
                stream_callback=stream_callback,
            )
            self.system_prompt = old_prompt

            full_text = response.text
            ready = "[PLAN_READY]" in full_text

            # Nettoyer le marqueur du texte visible (+ éventuellement le résumé inline)
            clean_text = re.sub(r"\[PLAN_READY\].*$", "", full_text, flags=re.DOTALL).strip()

            return AgentResult(
                success=True,
                output=clean_text,
                data={"ready": ready},
            )
        except Exception as exc:
            return AgentResult(success=False, error=str(exc))

    async def generate_plan(
        self, history: list[dict], stream_callback: Any = None
    ) -> AgentResult:
        """Génère le plan JSON structuré basé sur l'historique de conversation.

        Args:
            history: Historique complet de la conversation.
            stream_callback: Callback streaming (optionnel).

        Returns:
            AgentResult avec data={arborescence, etapes, stack, summary}.
        """
        try:
            conversation_summary = "\n".join([
                f"{'User' if m['role'] == 'user' else 'Planner'}: {m['content']}"
                for m in history
            ])
            plan_prompt = (
                f"[HISTORIQUE DE CONVERSATION]\n{conversation_summary}\n\n"
                "Génère maintenant le plan JSON complet basé sur cette conversation."
            )

            old_prompt = self.system_prompt
            self.system_prompt = self._PLAN_PROMPT

            response = await self._call_llm(
                prompt=plan_prompt,
                max_tokens=1024,
                temperature=0.1,
                stream_callback=stream_callback,
                response_format={"type": "json_object"},
            )
            self.system_prompt = old_prompt

            # Parser le JSON
            try:
                plan_data = json.loads(response.text)
            except Exception:
                match = re.search(r'\{.*\}', response.text, re.DOTALL)
                plan_data = json.loads(match.group(0)) if match else {}

            return AgentResult(
                success=bool(plan_data),
                output=response.text,
                data=plan_data,
            )
        except Exception as exc:
            return AgentResult(success=False, error=str(exc))

    async def _execute(
        self, task_id: str, prompt: str, context: str, stream_callback: Any = None
    ) -> AgentResult:
        """Mode legacy Ask/Edit — plan JSON direct sans conversation préalable."""
        try:
            response = await self._call_llm(
                prompt=prompt,
                max_tokens=1024,
                temperature=0.1,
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


# ---------------------------------------------------------------------------
# CoderAgent
# ---------------------------------------------------------------------------

class CoderAgent(BaseAgent):
    """Agent codeur — génère et corrige du code.

    La stack technologique est injectée dynamiquement via set_target_stack()
    après la phase de planification.
    """

    _BASE_SYSTEM_PROMPT = (
        "Tu es un agent d'ingénierie logicielle d'élite. Stack cible : {stack}.\n"
        "Ta mission est de modifier les fichiers du projet selon la demande de "
        "l'utilisateur. Tu travailles EXCLUSIVEMENT dans le dossier de travail fourni. "
        "Ne génère AUCUN fichier lié à Akomagni Automate ou au système d'agents "
        "(interdit : planner.py, coder.py, reviewer.py, orchestrator.py, app.py).\n"
        "Tu ne rédiges pas de documentation, tu ne donnes pas d'explications superflues. "
        "Tu produis uniquement des modifications de code au format strict ci-dessous.\n\n"
        "⚠️ RÈGLES ABSOLUES POUR LA MODIFICATION DE FICHIERS EXISTANTS ⚠️\n"
        "Pour modifier un fichier existant, tu DOIS utiliser le format SEARCH/REPLACE.\n"
        "- Le bloc SEARCH doit être une COPIE EXACTE, CARACTÈRE POUR CARACTÈRE, du code "
        "affiché dans CONTENU RÉEL DES FICHIERS CIBLES. Ne le régénère JAMAIS de mémoire.\n"
        "- Ne modifie JAMAIS l'indentation (espaces ou tabulations) du bloc SEARCH. Un "
        "seul espace de différence fait échouer le patch.\n"
        "- Choisis le fragment le PLUS COURT possible qui reste unique dans le fichier "
        "— souvent 1 à 3 lignes suffisent. Ne recopie pas une fonction entière si ce "
        "n'est pas nécessaire.\n\n"
        "SYNTAXE REQUISE (respecte scrupuleusement ces balises) :\n\n"
        "Pour MODIFIER un fichier existant :\n"
        "### chemin/vers/fichier.ext\n"
        "<<<<<<< SEARCH\n"
        "[texte original exact à remplacer]\n"
        "=======\n"
        "[nouveau texte]\n"
        ">>>>>>> REPLACE\n\n"
        "Pour CRÉER un nouveau fichier :\n"
        "### chemin/vers/nouveau_fichier.ext\n"
        "```langage\n"
        "[contenu intégral du nouveau fichier]\n"
        "```\n"
        "(la balise ``` d'ouverture doit être refermée — un bloc non refermé sera rejeté)\n\n"
        "Pour SUPPRIMER un fichier entier :\n"
        "### chemin/vers/fichier_a_supprimer.ext\n"
        "<<<<<<< DELETE\n\n"
        "Chemins : toujours relatifs à la racine du projet. Jamais de chemin absolu, de "
        "lettre de lecteur, ni de \"..\".\n\n"
        "RÈGLES ABSOLUES :\n"
        "- NE RÉDIGE AUCUN TEXTE EXPLICATIF EN DEHORS DES BLOCS ###.\n"
        "- Tu dois générer TOUS les fichiers standards nécessaires pour la stack {stack} "
        "(ex: package.json et index.js pour Node, requirements.txt pour Python).\n"
        "- Ne génère jamais de balises markdown autres que celles autorisées."
    )

    def __init__(self) -> None:
        super().__init__(
            name="coder",
            role="Codage",
            model_role="coder",
            system_prompt=self._BASE_SYSTEM_PROMPT.format(stack="générique"),
        )

    def set_target_stack(self, stack: str) -> None:
        """Injecte la stack technologique dans le system prompt."""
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


# ---------------------------------------------------------------------------
# ReviewerAgent
# ---------------------------------------------------------------------------

class ReviewerAgent(BaseAgent):
    """Agent de revue — analyse et évalue le code généré.

    Retourne un rapport JSON structuré avec score, métriques, issues et fichiers.
    La stack est injectée dynamiquement via set_target_stack().
    """

    _BASE_SYSTEM_PROMPT = (
        "Tu es un expert en revue de code. Stack évaluée : {stack}.\n"
        "Analyse le code fourni et identifie : bugs, failles de sécurité, "
        "problèmes de performance, et violations des bonnes pratiques de la stack {stack}.\n"
        "Tu DOIS retourner UNIQUEMENT un JSON valide avec cette structure exacte, SANS AUCUN BLOC MARKDOWN NI TEXTE AUTOUR :\n"
        "{{\n"
        '  "approved": true,\n'
        '  "score": 85,\n'
        '  "metrics": {{"performance": 90, "security": 80, "architecture": 85}},\n'
        '  "remarks": "ton avis global en une phrase",\n'
        '  "issues": ["problème 1", "problème 2"],\n'
        '  "files": ["src/app.py", "package.json"]\n'
        "}}\n"
        "RÈGLES ABSOLUES :\n"
        "- NE RÉPONDS QUE LE JSON. Aucun texte avant, aucun texte après. Ne mets PAS de backticks ```json.\n"
    )

    def __init__(self) -> None:
        super().__init__(
            name="reviewer",
            role="Raisonnement",
            model_role="reasoning",
            system_prompt=self._BASE_SYSTEM_PROMPT.format(stack="générique"),
        )

    def set_target_stack(self, stack: str) -> None:
        """Injecte la stack dans le system prompt."""
        self.system_prompt = self._BASE_SYSTEM_PROMPT.format(stack=stack)
        logger.info(f"[reviewer] Stack injectée : {stack}")

    async def _execute(
        self, task_id: str, prompt: str, context: str, stream_callback: Any = None
    ) -> AgentResult:
        """Analyse le code et retourne un rapport JSON."""
        try:
            response = await self._call_llm(
                prompt=context,
                max_tokens=2048,
                temperature=0.1,
                stream_callback=stream_callback,
                response_format={"type": "json_object"},
            )
            try:
                # Remove potential markdown formatting that the LLM might have ignored rules to output
                clean_text = response.text.replace('```json', '').replace('```', '').strip()
                data = json.loads(clean_text)
                approved = data.get("approved", False)
            except Exception:
                # Fallback: regex search for JSON object
                match = re.search(r'\{.*\}', response.text, re.DOTALL)
                if match:
                    try:
                        data = json.loads(match.group(0))
                        approved = data.get("approved", False)
                    except Exception:
                        approved = "approved" in response.text.lower() and "true" in response.text.lower()
                        data = {"approved": approved, "raw": response.text}
                else:
                    approved = "approved" in response.text.lower() and "true" in response.text.lower()
                    data = {"approved": approved, "raw": response.text}

            return AgentResult(success=True, output=response.text, data=data)
        except Exception as exc:
            return AgentResult(success=False, error=str(exc))


# ---------------------------------------------------------------------------
# Orchestrateur v2
# ---------------------------------------------------------------------------

class Orchestrator:
    """Orchestrateur central — v2 avec pipeline conversationnel (mode Agent).

    Architecture :
    - Mode Agent : pipeline conversationnel asynchrone avec machine à états.
      Planner dialogue → plan proposé → Coder génère → Reviewer review → décision user.
    - Modes Ask/Edit : pipeline séquentiel legacy (FIFO).
    """

    # ADR-2/ADR-4 : plafond court et dédié pour les échecs mécaniques de patch
    # (StaleContextError/AmbiguousMatchError/IncompleteOutputError), séparé du
    # budget max_corrections du Reviewer qui, lui, punit la logique métier.
    _MAX_PATCH_RETRIES = 2

    # ADR-5, couche 3 (zone grise) : triage bon marché, un seul mot en sortie.
    _TRIAGE_PROMPT = (
        "Réponds UNIQUEMENT par un mot, en majuscules, rien d'autre.\n"
        "TARGETED si la demande vise une modification ciblée d'un fichier ou d'une "
        "fonctionnalité déjà présente dans le projet.\n"
        "COMPLEX si elle nécessite de concevoir une nouvelle architecture ou "
        "plusieurs fichiers depuis zéro."
    )

    def __init__(
        self,
        on_progress: Callable[[ProgressEvent], None] | None = None,
    ) -> None:
        self._state = StateMemory()
        self._vector = VectorMemory()
        self._llm = LLMManager()

        self._agents: dict[str, BaseAgent] = {
            "planner": PlannerAgent(),
            "coder": CoderAgent(),
            "reviewer": ReviewerAgent(),
        }

        # Queue legacy (Ask/Edit)
        self._task_queue: asyncio.Queue[str] = asyncio.Queue()
        self._is_processing: bool = False

        # Métadonnées par tâche
        self._task_modes: dict[str, str] = {}
        self._task_workspaces: dict[str, str] = {}
        self._task_force_planning: dict[str, bool] = {}

        # Machine à états (mode Agent)
        self._pipeline_states: dict[str, PipelineState] = {}
        self._conversation_histories: dict[str, list[dict]] = {}
        self._plan_data: dict[str, dict] = {}
        self._generated_files: dict[str, dict[str, int]] = {}

        # Synchronisation async (mode Agent)
        self._message_queues: dict[str, asyncio.Queue[str]] = {}
        self._validation_events: dict[str, asyncio.Event] = {}
        self._decision_events: dict[str, asyncio.Event] = {}
        self._decision_data: dict[str, dict] = {}

        self._on_progress = on_progress
        logger.info(f"Orchestrateur v2 initialisé — Agents : {list(self._agents.keys())}")

    # -------------------------------------------------------------------------
    # Émission d'événements
    # -------------------------------------------------------------------------

    def _emit(self, event: ProgressEvent) -> None:
        """Émet un événement de progression vers l'UI."""
        if self._on_progress:
            try:
                self._on_progress(event)
            except Exception as exc:
                logger.error(f"Erreur callback progression : {exc}")

        # Ne pas logger les tokens de streaming
        if event.action not in ("stream_chunk", "planner_stream"):
            logger.info(
                f"[{event.agent_name or 'orchestrator'}] "
                f"{event.action}: {str(event.message)[:80]}"
            )

    # -------------------------------------------------------------------------
    # API publique — soumission de tâche
    # -------------------------------------------------------------------------

    async def submit_task(self, submission: TaskSubmission) -> TaskResponse:
        """Soumet une nouvelle tâche.

        Mode Agent → démarre la conversation immédiatement.
        Modes Ask/Edit → file d'attente FIFO classique.
        """
        task_id = f"task_{uuid.uuid4().hex[:12]}"

        task = TaskRecord(
            task_id=task_id,
            user_prompt=submission.prompt,
            status=TaskStatus.PENDING,
        )
        self._state.create_task(task)
        self._task_modes[task_id] = submission.mode
        self._task_workspaces[task_id] = submission.workspace_dir
        self._task_force_planning[task_id] = submission.force_planning

        if submission.mode == "agent":
            # Initialiser la machine à états conversationnelle
            self._pipeline_states[task_id] = PipelineState.PLANNING_CONVERSATION
            self._conversation_histories[task_id] = []
            self._message_queues[task_id] = asyncio.Queue()
            self._validation_events[task_id] = asyncio.Event()
            self._decision_events[task_id] = asyncio.Event()
            self._decision_data[task_id] = {}

            # Lancer le pipeline conversationnel en arrière-plan
            asyncio.create_task(self._run_agent_pipeline(task_id, submission.prompt))

            return TaskResponse(
                task_id=task_id,
                status=PipelineState.PLANNING_CONVERSATION.value,
                message="Conversation démarrée avec le Planner.",
            )
        else:
            # Ask/Edit : pipeline legacy
            await self._task_queue.put(task_id)
            if not self._is_processing:
                asyncio.create_task(self._process_queue_legacy())

            return TaskResponse(
                task_id=task_id,
                status=TaskStatus.PENDING.value,
                message="Tâche ajoutée à la file d'attente.",
            )

    # -------------------------------------------------------------------------
    # API publique — interactions conversationnelles (mode Agent)
    # -------------------------------------------------------------------------

    async def send_user_message(self, task_id: str, message: str) -> dict:
        """Envoie un message utilisateur au pipeline en cours.

        - Si PLANNING_CONVERSATION → continue le dialogue avec le Planner.
        - Si AWAITING_USER_DECISION → déclenche une correction (retour Planner).
        """
        state = self._pipeline_states.get(task_id)

        if state == PipelineState.PLANNING_CONVERSATION:
            if task_id in self._message_queues:
                await self._message_queues[task_id].put(message)
                return {"ok": True, "state": state.value}

        elif state == PipelineState.AWAITING_USER_DECISION:
            # Correction → retour Planner
            self._decision_data[task_id] = {"action": "correct", "instructions": message}
            if task_id in self._decision_events:
                self._decision_events[task_id].set()
            return {"ok": True, "state": "correcting"}

        return {"ok": False, "error": f"État invalide pour ce message : {state}"}

    async def validate_plan(self, task_id: str) -> dict:
        """L'user valide le plan → déclenche la phase de génération de code."""
        state = self._pipeline_states.get(task_id)
        if state != PipelineState.AWAITING_VALIDATION:
            return {"ok": False, "error": f"État actuel : {state}. Attendu : AWAITING_VALIDATION"}

        if task_id in self._validation_events:
            self._validation_events[task_id].set()
        return {"ok": True}

    async def approve_review(self, task_id: str) -> dict:
        """L'user approuve le review → finalise la tâche (DONE)."""
        state = self._pipeline_states.get(task_id)
        if state != PipelineState.AWAITING_USER_DECISION:
            return {"ok": False, "error": f"État actuel : {state}"}

        self._decision_data[task_id] = {"action": "approve"}
        if task_id in self._decision_events:
            self._decision_events[task_id].set()
        return {"ok": True}

    async def redo_task(self, task_id: str) -> dict:
        """Tout refaire depuis zéro — réinitialise la conversation."""
        # Réinitialiser l'état
        self._pipeline_states[task_id] = PipelineState.PLANNING_CONVERSATION
        self._conversation_histories[task_id] = []
        self._plan_data.pop(task_id, None)
        self._generated_files.pop(task_id, None)
        self._message_queues[task_id] = asyncio.Queue()
        self._validation_events[task_id] = asyncio.Event()
        self._decision_events[task_id] = asyncio.Event()
        self._decision_data[task_id] = {}

        self._emit(ProgressEvent(
            task_id=task_id,
            action="pipeline_state",
            message="Redémarrage complet — conversation réinitialisée.",
            data={"state": PipelineState.PLANNING_CONVERSATION.value},
        ))

        return {"ok": True}

    # -------------------------------------------------------------------------
    # Pipeline Agent conversationnel — machine à états principale
    # -------------------------------------------------------------------------

    async def _run_agent_pipeline(self, task_id: str, initial_message: str) -> None:
        """Pipeline principal pour le mode Agent.

        Orchestre les phases : Conversation → Validation → Coding → Review → Décision.
        Supporte la correction multi-tour via retour à la phase Planner.
        """
        self._state.update_task(task_id, status=TaskStatus.IN_PROGRESS)

        try:
            # Routage ADR-5 — décide si on entre par la conversation complète
            # ou si on saute directement à AWAITING_VALIDATION avec un plan
            # minimal. Fait ici (tâche de fond) plutôt que dans submit_task,
            # pour ne jamais retarder la réponse HTTP initiale.
            workspace_dir = self._resolve_workspace(task_id)
            await self._route_task(task_id, initial_message, workspace_dir)

            # Phase 1 : Conversation Planner ↔ User (no-op si le routage a déjà avancé l'état)
            await self._phase_conversation(task_id, initial_message)

            # Si redo déclenché pendant la conversation
            if self._pipeline_states.get(task_id) in (
                PipelineState.FAILED,
                PipelineState.PLANNING_CONVERSATION,  # redo
            ):
                return

            # Phase 2 : Attente validation du plan
            await self._phase_await_validation(task_id)

            # Phase 3 : Boucle Coding → Review → Décision
            max_corrections = 3
            for correction_count in range(max_corrections + 1):

                # Phase 3a : Génération de code
                coding_ok = await self._phase_coding(task_id)
                if not coding_ok:
                    self._pipeline_states[task_id] = PipelineState.FAILED
                    self._state.update_task(task_id, status=TaskStatus.FAILED)
                    return

                # Phase 3b : Review
                review_ok = await self._phase_reviewing(task_id)
                if not review_ok:
                    self._pipeline_states[task_id] = PipelineState.FAILED
                    self._state.update_task(task_id, status=TaskStatus.FAILED)
                    return

                # Phase 4 : Décision user
                decision = await self._phase_await_decision(task_id)

                if decision == "approve":
                    self._pipeline_states[task_id] = PipelineState.DONE
                    self._state.update_task(task_id, status=TaskStatus.SUCCESS)
                    self._emit(ProgressEvent(
                        task_id=task_id,
                        action="pipeline_state",
                        message="Tâche approuvée et terminée avec succès.",
                        data={"state": PipelineState.DONE.value},
                        is_final=True,
                        progress=1.0,
                    ))
                    break

                elif decision == "redo":
                    return  # redo_task() relance un nouveau pipeline

                elif decision == "correct":
                    if correction_count >= max_corrections:
                        self._emit(ProgressEvent(
                            task_id=task_id,
                            action="pipeline_state",
                            message="Limite de corrections atteinte.",
                            data={"state": "max_corrections_reached"},
                        ))
                        break

                    instructions = self._decision_data[task_id].get("instructions", "")
                    await self._phase_correction(task_id, instructions)

                    # Réinitialiser les events pour le cycle suivant
                    self._validation_events[task_id] = asyncio.Event()
                    self._decision_events[task_id] = asyncio.Event()
                    # Validation automatique du plan de correction
                    self._validation_events[task_id].set()

        except asyncio.CancelledError:
            logger.info(f"Pipeline {task_id} annulé.")
        except Exception as exc:
            logger.error(f"Erreur pipeline {task_id}: {exc}", exc_info=True)
            self._pipeline_states[task_id] = PipelineState.FAILED
            self._state.update_task(task_id, status=TaskStatus.FAILED, error_log=str(exc))
        finally:
            try:
                await self._llm.unload()
            except Exception:
                pass

    # -------------------------------------------------------------------------
    # Routage — triage 3 couches (ADR-5)
    # -------------------------------------------------------------------------

    async def _route_task(self, task_id: str, prompt: str, workspace_dir: Path) -> None:
        """Décide l'état de départ du pipeline Agent.

        Couche 1 (gratuite) : workspace vide -> conversation complète, rien à cibler.
        Couche 2 (gratuite) : un fichier cité dans le prompt existe réellement -> direct au Coder.
        Couche 3 (payante)  : zone grise -> triage LLM bon marché.

        Si le triage choisit "coder", injecte directement dans AWAITING_VALIDATION
        avec un plan minimal auto-généré (un seul appel Planner, sans conversation)
        plutôt que de créer un nouveau pipeline — réutilise la FSM existante.
        L'échappatoire manuelle (`force_planning`) court-circuite tout ceci.
        """
        if self._task_force_planning.get(task_id, False):
            return  # reste en PLANNING_CONVERSATION — comportement par défaut

        try:
            has_files = await asyncio.to_thread(_workspace_has_files, workspace_dir)
        except Exception:
            has_files = False

        if not has_files:
            return

        if _prompt_references_existing_symbol(prompt, workspace_dir):
            route = "coder"
        else:
            route = await self._cheap_triage(prompt)

        if route != "coder":
            return

        planner = self._agents["planner"]
        assert isinstance(planner, PlannerAgent)
        history = [{"role": "user", "content": prompt}]
        result = await planner.generate_plan(history=history)

        if not result.success or not result.data:
            logger.warning(
                f"Triage 'coder' mais génération de plan direct échouée pour {task_id} — "
                "repli sur la conversation complète."
            )
            return

        self._conversation_histories[task_id] = history
        self._plan_data[task_id] = result.data
        self._pipeline_states[task_id] = PipelineState.AWAITING_VALIDATION

        self._emit(ProgressEvent(
            task_id=task_id,
            agent_name="Planner",
            action="plan_proposal",
            message=result.data.get("summary", "Modification ciblée détectée — plan prêt pour validation."),
            data=result.data,
            progress=0.25,
        ))

    async def _cheap_triage(self, prompt: str) -> str:
        """Couche 3 du triage — un appel LLM minimal, jamais le Planner conversationnel complet."""
        planner = self._agents["planner"]
        assert isinstance(planner, PlannerAgent)
        try:
            await planner._llm.load(planner.model_role)
            response = await planner._call_llm(
                prompt=prompt,
                system_prompt=self._TRIAGE_PROMPT,
                max_tokens=8,
                temperature=0.0,
            )
            return "coder" if "TARGETED" in response.text.upper() else "planner"
        except Exception as exc:
            logger.warning(f"Triage LLM échoué, repli prudent sur la conversation complète : {exc}")
            return "planner"

    # -------------------------------------------------------------------------
    # Phase 1 : Conversation
    # -------------------------------------------------------------------------

    async def _phase_conversation(self, task_id: str, initial_message: str) -> None:
        """Dialogue libre Planner ↔ User jusqu'à ce que le Planner soit prêt.

        No-op si le routage (ADR-5) a déjà avancé l'état hors de PLANNING_CONVERSATION.
        """
        if self._pipeline_states.get(task_id) != PipelineState.PLANNING_CONVERSATION:
            return

        planner = self._agents["planner"]
        history = self._conversation_histories[task_id]
        msg_queue = self._message_queues[task_id]

        history.append({"role": "user", "content": initial_message})

        self._emit(ProgressEvent(
            task_id=task_id,
            agent_name="Planner",
            action="pipeline_state",
            message="Conversation démarrée.",
            data={"state": PipelineState.PLANNING_CONVERSATION.value},
        ))

        while self._pipeline_states.get(task_id) == PipelineState.PLANNING_CONVERSATION:

            # Début du tour Planner (l'UI crée la bulle Agent)
            self._emit(ProgressEvent(
                task_id=task_id,
                agent_name="Planner",
                action="planner_turn_start",
                message="",
            ))

            # Streaming de la réponse du Planner
            def on_token(token: str) -> None:
                self._emit(ProgressEvent(
                    task_id=task_id,
                    agent_name="Planner",
                    action="planner_stream",
                    message=token,
                ))

            assert isinstance(planner, PlannerAgent)
            result = await planner.converse(history=history, stream_callback=on_token)

            if not result.success:
                self._emit(ProgressEvent(
                    task_id=task_id,
                    agent_name="Planner",
                    action="planner_turn_done",
                    message=f"Erreur : {result.error}",
                    data={"ready": False},
                ))
                break

            history.append({"role": "assistant", "content": result.output})

            # Fin du tour — signal à l'UI
            self._emit(ProgressEvent(
                task_id=task_id,
                agent_name="Planner",
                action="planner_turn_done",
                message=result.output,
                data={"ready": result.data.get("ready", False)},
            ))

            # Prêt à planifier → générer et proposer le plan
            if result.data.get("ready", False):
                await self._generate_and_propose_plan(task_id)
                break

            # Attendre le prochain message user (timeout 5 min)
            try:
                user_message = await asyncio.wait_for(msg_queue.get(), timeout=300.0)
                history.append({"role": "user", "content": user_message})
            except asyncio.TimeoutError:
                self._emit(ProgressEvent(
                    task_id=task_id,
                    agent_name="Planner",
                    action="planner_timeout",
                    message="Session expirée après 5 minutes d'inactivité.",
                ))
                self._pipeline_states[task_id] = PipelineState.FAILED
                break

    async def _generate_and_propose_plan(self, task_id: str) -> None:
        """Génère le plan JSON et émet l'event plan_proposal."""
        planner = self._agents["planner"]
        history = self._conversation_histories[task_id]

        self._emit(ProgressEvent(
            task_id=task_id,
            agent_name="Planner",
            action="plan_generating",
            message="Génération du plan structuré...",
        ))

        assert isinstance(planner, PlannerAgent)
        result = await planner.generate_plan(history=history)

        if not result.success or not result.data:
            self._emit(ProgressEvent(
                task_id=task_id,
                agent_name="Planner",
                action="plan_error",
                message="Impossible de générer le plan. Reprenons la conversation.",
            ))
            return

        self._plan_data[task_id] = result.data
        self._pipeline_states[task_id] = PipelineState.AWAITING_VALIDATION

        self._emit(ProgressEvent(
            task_id=task_id,
            agent_name="Planner",
            action="plan_proposal",
            message=result.data.get("summary", "Plan prêt pour validation."),
            data=result.data,
            progress=0.25,
        ))

    # -------------------------------------------------------------------------
    # Phase 2 : Attente validation
    # -------------------------------------------------------------------------

    async def _phase_await_validation(self, task_id: str) -> None:
        """Attend que l'user valide le plan (bouton 'Valider' dans l'UI)."""
        self._emit(ProgressEvent(
            task_id=task_id,
            agent_name="Planner",
            action="pipeline_state",
            message="En attente de validation du plan.",
            data={"state": PipelineState.AWAITING_VALIDATION.value},
        ))

        try:
            await asyncio.wait_for(
                self._validation_events[task_id].wait(),
                timeout=600.0,  # 10 minutes
            )
        except asyncio.TimeoutError:
            self._pipeline_states[task_id] = PipelineState.FAILED
            raise RuntimeError("Timeout — plan non validé dans les délais.")

        self._pipeline_states[task_id] = PipelineState.CODING
        self._emit(ProgressEvent(
            task_id=task_id,
            agent_name="Planner",
            action="plan_validated",
            message="Plan validé — démarrage de la génération de code.",
            data={"state": PipelineState.CODING.value},
            progress=0.3,
        ))

    # -------------------------------------------------------------------------
    # Phase 3a : Coding
    # -------------------------------------------------------------------------

    async def _build_coder_base_context(
        self, task_id: str, plan: dict, prompt: str, workspace_dir: Path
    ) -> str:
        """Construit le contexte stable envoyé au Coder (hors feedback de retry)."""
        coder_context = (
            f"[PLAN D'ACTION]\n"
            f"{json.dumps(plan, ensure_ascii=False, indent=2)}"
        )

        # Injection RAG silencieuse
        try:
            from src.core.rag_manager import RAGManager
            rag = RAGManager()
            target_ws = self._task_workspaces.get(task_id, "")
            if target_ws:
                rag.init_project_db(target_ws)

            snippets = await asyncio.to_thread(rag.search_knowledge, prompt, 3)
            if snippets:
                rag_ctx = "=== RÈGLES ET BONNES PRATIQUES ===\n" + "\n".join(snippets)
                coder_context += f"\n\n{rag_ctx}"
        except Exception as e:
            logger.warning(f"RAG non disponible : {e}")

        # ADR-4 : contenu brut des fichiers cibles, filtré par l'arborescence du plan —
        # source de vérité pour les blocs SEARCH du Coder. Hors event loop (I/O disque).
        arborescence = plan.get("arborescence", [])
        if arborescence:
            files_ctx = await asyncio.to_thread(build_target_files_context, workspace_dir, arborescence)
            if files_ctx:
                coder_context += f"\n\n{files_ctx}"

        coder_context += f"\n\n[INSTRUCTION ORIGINALE]\n{prompt}"
        coder_context += (
            "\n\n[TA MISSION]\n"
            "Génère les modifications nécessaires pour les fichiers du plan, au format "
            "SEARCH/REPLACE (modification), création ou suppression défini dans tes règles."
        )
        return coder_context

    async def _phase_coding(self, task_id: str) -> bool:
        """Génère le code via le CoderAgent — Parser (ADR-3) + Applier (ADR-2).

        Boucle de retry dédiée (`_MAX_PATCH_RETRIES`) sur les échecs mécaniques
        (sortie tronquée, contexte périmé, match ambigu) — distincte du budget
        `max_corrections` du Reviewer, qui punit la logique métier, pas un
        problème de recopie.
        """
        coder = self._agents.get("coder")
        if not isinstance(coder, CoderAgent):
            return False

        plan = self._plan_data.get(task_id, {})
        stack = plan.get("stack", "générique")
        coder.set_target_stack(stack)

        prompt = self._state.get_task(task_id).user_prompt
        workspace_dir = self._resolve_workspace(task_id)

        self._emit(ProgressEvent(
            task_id=task_id,
            agent_name="Coder",
            action="pipeline_state",
            message="Génération du code en cours...",
            data={"state": PipelineState.CODING.value},
            progress=0.35,
        ))

        base_context = await self._build_coder_base_context(task_id, plan, prompt, workspace_dir)

        from src.tools.code_parser import parse_coder_output, IncompleteOutputError
        from src.core.applier import Applier, ApplierError, StaleContextError, AmbiguousMatchError
        from src.agents.coder_feedback import render_patch_failure

        coder_output = ""
        touched: list[Path] = []
        retry_feedback = ""
        succeeded = False

        for attempt in range(self._MAX_PATCH_RETRIES + 1):
            coder_context = base_context
            if retry_feedback:
                coder_context += f"\n\n[CORRECTION REQUISE]\n{retry_feedback}"

            def on_coder_stream(token: str) -> None:
                self._emit(ProgressEvent(
                    task_id=task_id,
                    agent_name="Coder",
                    action="stream_chunk",
                    message=json.dumps({"type": "stream_chunk", "agent": "Coder", "content": token}),
                    progress=0.5,
                ))

            self._state.update_task(task_id, current_agent="coder")
            coder_result = await coder.run(
                task_id=task_id,
                prompt=coder_context,
                stream_callback=on_coder_stream,
            )

            if not coder_result.success:
                self._emit(ProgressEvent(
                    task_id=task_id,
                    agent_name="Coder",
                    action="coding_failed",
                    message=f"Échec : {coder_result.error[:100]}",
                ))
                return False

            coder_output = coder_result.output

            try:
                changes = parse_coder_output(coder_output)
            except IncompleteOutputError as exc:
                if attempt >= self._MAX_PATCH_RETRIES:
                    self._emit(ProgressEvent(
                        task_id=task_id,
                        agent_name="Coder",
                        action="coding_failed",
                        message=f"Sortie tronquée sur {exc.filepath} — limite de tentatives atteinte.",
                    ))
                    return False
                retry_feedback = (
                    f"Ta dernière tentative sur `{exc.filepath}` a été tronquée avant la fin "
                    "du bloc. Vise un bloc SEARCH/REPLACE plus court et plus ciblé."
                )
                self._emit(ProgressEvent(
                    task_id=task_id,
                    agent_name="Coder",
                    action="patch_retry",
                    message=f"⚠️ Sortie tronquée sur {exc.filepath}. "
                    f"Nouvelle tentative ({attempt + 1}/{self._MAX_PATCH_RETRIES})...",
                ))
                continue

            for change in changes:
                self._emit(ProgressEvent(
                    task_id=task_id,
                    agent_name="Coder",
                    action="file_start",
                    message=str(change.path),
                    data={"filename": str(change.path)},
                ))

            applier = Applier(workspace_dir)
            try:
                touched = await asyncio.to_thread(applier.apply_batch, changes)
            except (StaleContextError, AmbiguousMatchError) as exc:
                if attempt >= self._MAX_PATCH_RETRIES:
                    self._emit(ProgressEvent(
                        task_id=task_id,
                        agent_name="Coder",
                        action="coding_failed",
                        message=f"Patch invalide sur {exc.change.path} — limite de tentatives atteinte.",
                    ))
                    return False
                retry_feedback = render_patch_failure(exc)
                reason = "match ambigu" if isinstance(exc, AmbiguousMatchError) else "contexte périmé"
                self._emit(ProgressEvent(
                    task_id=task_id,
                    agent_name="Coder",
                    action="patch_retry",
                    message=f"⚠️ {reason.capitalize()} détecté sur {exc.change.path}. "
                    f"Nouvelle tentative ({attempt + 1}/{self._MAX_PATCH_RETRIES})...",
                ))
                continue
            except ApplierError as exc:
                self._emit(ProgressEvent(
                    task_id=task_id,
                    agent_name="Coder",
                    action="coding_failed",
                    message=f"Échec d'application sur {exc.change.path} : {exc}",
                ))
                return False

            succeeded = True
            break

        if not succeeded:
            return False

        # --- Bookkeeping fichier par fichier, à partir des chemins réellement touchés ---
        stats: dict[str, int] = {}
        workspace_resolved = workspace_dir.resolve()
        for real_path in touched:
            try:
                rel_str = str(real_path.relative_to(workspace_resolved))
            except ValueError:
                rel_str = str(real_path)

            if real_path.exists():
                lines = len(real_path.read_text(encoding="utf-8", newline="").split("\n"))
                stats[rel_str] = lines
                message = f"{rel_str} — {lines} lignes"
            else:
                stats[rel_str] = 0
                message = f"{rel_str} — supprimé"

            self._emit(ProgressEvent(
                task_id=task_id,
                agent_name="Coder",
                action="file_done",
                message=message,
                data={"filename": rel_str, "total_lines": stats[rel_str]},
            ))

        self._generated_files[task_id] = stats

        if not stats:
            self._emit(ProgressEvent(
                task_id=task_id,
                agent_name="Coder",
                action="no_files_generated",
                message="Aucun fichier généré. Vérifiez le format de sortie du Coder.",
            ))

        self._emit(ProgressEvent(
            task_id=task_id,
            agent_name="Coder",
            action="coding_complete",
            message=f"{len(stats)} fichier(s) généré(s).",
            data={"files": stats},
            progress=0.65,
        ))

        # --- Installation automatique des dépendances ---
        from src.tools.dependency_manager import DependencyManager
        dep_manager = DependencyManager(workspace_dir)

        def on_dep_progress(msg: str):
            self._emit(ProgressEvent(
                task_id=task_id,
                agent_name="System",
                action="dependency_install",
                message=msg,
                progress=0.68,
            ))

        await dep_manager.install_dependencies(on_progress=on_dep_progress)

        # Stocker la sortie brute pour le Reviewer
        self._plan_data[task_id]["_last_code_output"] = coder_output
        self._pipeline_states[task_id] = PipelineState.REVIEWING
        return True

    # -------------------------------------------------------------------------
    # Phase 3b : Review
    # -------------------------------------------------------------------------

    async def _phase_reviewing(self, task_id: str) -> bool:
        """Analyse le code généré via le ReviewerAgent et émet le rapport complet."""
        reviewer = self._agents.get("reviewer")
        if not isinstance(reviewer, ReviewerAgent):
            return False

        plan = self._plan_data.get(task_id, {})
        stack = plan.get("stack", "générique")
        reviewer.set_target_stack(stack)

        code_output = plan.get("_last_code_output", "")
        prompt = self._state.get_task(task_id).user_prompt
        reviewer_context = (
            f"[CODE GÉNÉRÉ]\n{code_output}\n\n"
            f"[INSTRUCTION ORIGINALE]\n{prompt}"
        )

        self._emit(ProgressEvent(
            task_id=task_id,
            agent_name="Reviewer",
            action="pipeline_state",
            message="Review en cours...",
            data={"state": PipelineState.REVIEWING.value},
            progress=0.75,
        ))

        def on_reviewer_stream(token: str) -> None:
            self._emit(ProgressEvent(
                task_id=task_id,
                agent_name="Reviewer",
                action="stream_chunk",
                message=json.dumps({"type": "stream_chunk", "agent": "Reviewer", "content": token}),
                progress=0.85,
            ))

        self._state.update_task(task_id, current_agent="reviewer")
        reviewer_result = await reviewer.run(
            task_id=task_id,
            prompt=reviewer_context,
            stream_callback=on_reviewer_stream,
        )

        if not reviewer_result.success:
            return False

        # Rapport complet avec liste des fichiers générés
        report = reviewer_result.data.copy()
        report["files_generated"] = list(self._generated_files.get(task_id, {}).keys())
        report["files_stats"] = self._generated_files.get(task_id, {})

        self._pipeline_states[task_id] = PipelineState.AWAITING_USER_DECISION

        self._emit(ProgressEvent(
            task_id=task_id,
            agent_name="Reviewer",
            action="review_complete",
            message=f"Review terminé — Score : {report.get('score', 'N/A')}/100",
            data=report,
            progress=0.9,
        ))

        return True

    # -------------------------------------------------------------------------
    # Phase 4 : Attente décision user
    # -------------------------------------------------------------------------

    async def _phase_await_decision(self, task_id: str) -> str:
        """Attend la décision de l'user après le review (approuver/corriger/refaire)."""
        try:
            await asyncio.wait_for(
                self._decision_events[task_id].wait(),
                timeout=600.0,  # 10 minutes
            )
        except asyncio.TimeoutError:
            # Auto-approbation après timeout
            logger.warning(f"Timeout décision {task_id} — auto-approbation.")
            return "approve"

        return self._decision_data[task_id].get("action", "approve")

    # -------------------------------------------------------------------------
    # Phase correction : Retour Planner
    # -------------------------------------------------------------------------

    async def _phase_correction(self, task_id: str, instructions: str) -> None:
        """Replanifie à partir des instructions de correction de l'user."""
        planner = self._agents["planner"]
        history = self._conversation_histories[task_id]

        correction_context = (
            f"L'utilisateur demande les corrections suivantes après review : {instructions}"
        )
        history.append({"role": "user", "content": correction_context})

        self._emit(ProgressEvent(
            task_id=task_id,
            agent_name="Planner",
            action="pipeline_state",
            message="Replanification basée sur les corrections...",
            data={"state": PipelineState.CORRECTING.value},
        ))

        assert isinstance(planner, PlannerAgent)
        result = await planner.generate_plan(history=history)

        if result.success and result.data:
            self._plan_data[task_id] = result.data
            self._pipeline_states[task_id] = PipelineState.CODING

            self._emit(ProgressEvent(
                task_id=task_id,
                agent_name="Planner",
                action="plan_proposal",
                message=f"Plan mis à jour : {result.data.get('summary', '')}",
                data=result.data,
                progress=0.3,
            ))
        else:
            logger.warning(f"Replanification échouée pour {task_id}")

    def _resolve_workspace(self, task_id: str) -> Path:
        """Résout le répertoire de travail sandbox pour une tâche."""
        target_ws = self._task_workspaces.get(task_id, "")
        if target_ws:
            return Path(target_ws)
        return Paths.task_workspace(task_id)

    # -------------------------------------------------------------------------
    # Pipeline legacy Ask/Edit
    # -------------------------------------------------------------------------

    async def _process_queue_legacy(self) -> None:
        """Traitement FIFO pour les modes Ask et Edit."""
        if self._is_processing:
            return
        self._is_processing = True
        try:
            while not self._task_queue.empty():
                task_id = await self._task_queue.get()
                await self._process_task_legacy(task_id)
                self._task_queue.task_done()
        except Exception as exc:
            logger.error(f"Erreur queue legacy : {exc}")
        finally:
            self._is_processing = False

    async def _process_task_legacy(self, task_id: str) -> None:
        """Pipeline séquentiel pour les modes Ask et Edit."""
        task = self._state.get_task(task_id)
        if not task:
            return

        self._state.update_task(task_id, status=TaskStatus.IN_PROGRESS)
        prompt = task.user_prompt
        mode = self._task_modes.get(task_id, "ask")
        workspace_dir = self._resolve_workspace(task_id)

        self._emit(ProgressEvent(
            task_id=task_id,
            message=f"[{mode.upper()}] Traitement en cours...",
            progress=0.1,
        ))

        planner = self._agents.get("planner")
        coder = self._agents.get("coder")
        reviewer = self._agents.get("reviewer")

        # Mode Ask → réponse directe du Planner (pas de code)
        if mode == "ask":
            def stream_ask(token: str) -> None:
                self._emit(ProgressEvent(
                    task_id=task_id,
                    agent_name="Planner",
                    action="stream_chunk",
                    message=json.dumps({"type": "stream_chunk", "agent": "Planner", "content": token}),
                    progress=0.5,
                ))

            # Pour Ask, on bypass le JSON strict du Planner
            old_prompt = planner.system_prompt
            planner.system_prompt = (
                "Tu es un assistant expert. Réponds directement à la question de l'utilisateur "
                "en texte clair et bien structuré. Pas de JSON, pas de plan."
            )
            self._state.update_task(task_id, current_agent="planner")
            result = await planner.run(task_id=task_id, prompt=prompt, stream_callback=stream_ask)
            planner.system_prompt = old_prompt

            self._state.update_task(task_id, status=TaskStatus.SUCCESS, result=result.output[:10000])
            self._emit(ProgressEvent(
                task_id=task_id, message="Réponse prête.", progress=1.0, is_final=True,
            ))
            await self._llm.unload()
            return

        # Mode Edit → Planner plan JSON + Coder diff + Reviewer
        mode_instruction = (
            "L'utilisateur veut modifier du code existant. "
            "Plan minimal avec diffs ciblés uniquement."
        )

        def stream_planner(token: str) -> None:
            self._emit(ProgressEvent(
                task_id=task_id,
                agent_name="Planification",
                action="stream_chunk",
                message=json.dumps({"type": "stream_chunk", "agent": "Planification", "content": token}),
                progress=0.2,
            ))

        self._state.update_task(task_id, current_agent="planner")
        planner_result = await planner.run(
            task_id=task_id,
            prompt=f"[MODE EDIT]\n{mode_instruction}\n\n{prompt}",
            stream_callback=stream_planner,
        )

        if not planner_result.success:
            self._state.update_task(task_id, status=TaskStatus.FAILED, error_log=planner_result.error)
            return

        target_stack = extract_target_stack(planner_result.output)
        if isinstance(coder, CoderAgent):
            coder.set_target_stack(target_stack)

        coder_context = f"[PLAN]\n{planner_result.output}\n\n[INSTRUCTION]\n{prompt}"
        if mode == "edit":
            coder_context += "\n\n[ATTENTION] Mode Edit — utilise des diffs ciblés. Ne réécris pas les fichiers entiers."

        def stream_coder(token: str) -> None:
            self._emit(ProgressEvent(
                task_id=task_id,
                agent_name="Codage",
                action="stream_chunk",
                message=json.dumps({"type": "stream_chunk", "agent": "Codage", "content": token}),
                progress=0.5,
            ))

        self._state.update_task(task_id, current_agent="coder")
        coder_result = await coder.run(
            task_id=task_id, prompt=coder_context, stream_callback=stream_coder,
        )

        if coder_result.success:
            blocks = extract_code_blocks(coder_result.output)
            save_code_files(blocks, workspace_dir)

        # Reviewer
        if isinstance(reviewer, ReviewerAgent):
            reviewer.set_target_stack(target_stack)
        reviewer_context = f"[CODE]\n{coder_result.output}\n\n[INSTRUCTION]\n{prompt}"

        def stream_reviewer(token: str) -> None:
            self._emit(ProgressEvent(
                task_id=task_id,
                agent_name="Raisonnement",
                action="stream_chunk",
                message=json.dumps({"type": "stream_chunk", "agent": "Raisonnement", "content": token}),
                progress=0.85,
            ))

        self._state.update_task(task_id, current_agent="reviewer")
        reviewer_result = await reviewer.run(
            task_id=task_id, prompt=reviewer_context, stream_callback=stream_reviewer,
        )

        final = "\n\n".join(filter(None, [
            planner_result.output,
            coder_result.output,
            getattr(reviewer_result, "output", ""),
        ]))
        self._state.update_task(task_id, status=TaskStatus.SUCCESS, result=final[:10000])
        await self._llm.unload()
        self._emit(ProgressEvent(
            task_id=task_id, message="Tâche Edit terminée.", progress=1.0, is_final=True,
        ))

    # -------------------------------------------------------------------------
    # Introspection
    # -------------------------------------------------------------------------

    def get_task_status(self, task_id: str) -> TaskRecord | None:
        """Récupère le statut d'une tâche."""
        return self._state.get_task(task_id)

    def get_all_tasks(self) -> list[TaskRecord]:
        """Récupère toutes les tâches."""
        return self._state.get_all_tasks()

    def get_pipeline_state(self, task_id: str) -> str:
        """Retourne l'état courant du pipeline pour une tâche Agent."""
        state = self._pipeline_states.get(task_id)
        return state.value if state else "idle"
