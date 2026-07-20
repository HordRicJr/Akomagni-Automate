"""
Point d'entrée FastAPI pour l'application Akomagni Automate — v2.

Endpoints REST :
- POST /tasks                   : Soumettre une tâche (Ask/Edit/Agent)
- POST /tasks/{id}/message      : Envoyer un message au Planner (conversation)
- POST /tasks/{id}/validate     : Valider le plan → déclenche le Coder
- POST /tasks/{id}/approve      : Approuver le review → finalise
- POST /tasks/{id}/correct      : Envoyer une correction → retour Planner
- POST /tasks/{id}/redo         : Tout refaire depuis zéro
- GET  /tasks/{id}/state        : État courant du pipeline
- GET  /tasks/{id}              : Détails d'une tâche
- GET  /tasks                   : Liste toutes les tâches
- WS  /ws/progress              : Streaming des événements
- POST /rag/index               : Indexer dans la mémoire globale
- POST /rag/index-project       : Indexer un projet dans workspace_target
"""

from __future__ import annotations

import os
os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["TRANSFORMERS_OFFLINE"] = "1"
os.environ["HF_DATASETS_OFFLINE"] = "1"

import asyncio
import json
from contextlib import asynccontextmanager
from typing import AsyncGenerator, Any

from pydantic import BaseModel

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from loguru import logger

from src.agents.orchestrator import (
    Orchestrator,
    ProgressEvent,
    TaskSubmission,
    TaskResponse,
)
from src.core.config import settings
from src.core.rag_manager import RAGManager
from src.core.memory.state import TaskRecord
from fastapi.middleware.cors import CORSMiddleware


class RAGIndexRequest(BaseModel):
    directory_path: str


class UserMessageRequest(BaseModel):
    message: str


class CorrectionRequest(BaseModel):
    instructions: str


# ---------------------------------------------------------------------------
# WebSocket Manager — broadcast des événements de progression
# ---------------------------------------------------------------------------


class ConnectionManager:
    """Gère les connexions WebSocket pour le streaming de progression."""

    def __init__(self) -> None:
        self._connections: list[WebSocket] = []

    async def connect(self, websocket: WebSocket) -> None:
        """Accepte et enregistre une nouvelle connexion WebSocket."""
        await websocket.accept()
        self._connections.append(websocket)
        logger.info(f"WebSocket connecté — {len(self._connections)} client(s)")

    def disconnect(self, websocket: WebSocket) -> None:
        """Supprime une connexion WebSocket fermée."""
        if websocket in self._connections:
            self._connections.remove(websocket)
        logger.info(f"WebSocket déconnecté — {len(self._connections)} client(s)")

    async def broadcast(self, event: ProgressEvent) -> None:
        """Envoie un événement à toutes les connexions actives."""
        data = event.model_dump_json()
        disconnected: list[WebSocket] = []

        for ws in self._connections:
            try:
                await ws.send_text(data)
            except Exception:
                disconnected.append(ws)

        for ws in disconnected:
            self.disconnect(ws)


# ---------------------------------------------------------------------------
# Initialisation
# ---------------------------------------------------------------------------


ws_manager = ConnectionManager()
orchestrator: Orchestrator | None = None


def _on_progress_sync(event: ProgressEvent) -> None:
    """Callback synchrone pour l'orchestrateur.

    Envoie l'événement via WebSocket de manière asynchrone
    en utilisant asyncio.create_task.
    """
    try:
        loop = asyncio.get_running_loop()
        loop.create_task(ws_manager.broadcast(event))
    except RuntimeError:
        # Pas de boucle événementielle active
        logger.debug(f"Progression (hors boucle) : {event.message}")


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """Cycle de vie de l'application FastAPI."""
    global orchestrator

    logger.info("╔══════════════════════════════════════════════════╗")
    logger.info("║   Akomagni Automate — Backend démarré            ║")
    logger.info("╚══════════════════════════════════════════════════╝")

    orchestrator = Orchestrator(on_progress=_on_progress_sync)

    yield

    logger.info("Backend arrêté.")


# ---------------------------------------------------------------------------
# Application FastAPI
# ---------------------------------------------------------------------------


app = FastAPI(
    title="Akomagni Automate",
    description="API REST pour le système multi-agents local.",
    version="0.1.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ---------------------------------------------------------------------------
# Endpoints REST
# ---------------------------------------------------------------------------


@app.post("/tasks", response_model=TaskResponse, status_code=201)
async def create_task(submission: TaskSubmission) -> TaskResponse:
    """Soumet une nouvelle tâche à la file d'attente des agents.

    Args:
        submission: La requête utilisateur contenant le prompt.

    Returns:
        Réponse avec l'ID de la tâche et son statut initial.
    """
    if orchestrator is None:
        raise HTTPException(status_code=503, detail="Orchestrateur non initialisé")

    return await orchestrator.submit_task(submission)


@app.get("/tasks/{task_id}", response_model=TaskRecord)
async def get_task(task_id: str) -> TaskRecord:
    """Récupère le statut et les détails d'une tâche.

    Args:
        task_id: L'identifiant unique de la tâche.

    Returns:
        Les détails complets de la tâche.
    """
    if orchestrator is None:
        raise HTTPException(status_code=503, detail="Orchestrateur non initialisé")

    task = orchestrator.get_task_status(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail=f"Tâche introuvable : {task_id}")
    return task


@app.get("/tasks", response_model=list[TaskRecord])
async def list_tasks() -> list[TaskRecord]:
    """Liste toutes les tâches (récentes en premier).

    Returns:
        Liste de toutes les tâches enregistrées.
    """
    if orchestrator is None:
        raise HTTPException(status_code=503, detail="Orchestrateur non initialisé")

    return orchestrator.get_all_tasks()


@app.get("/health")
async def health_check() -> dict[str, str]:
    """Endpoint de santé pour vérifier que le backend est opérationnel."""
    return {"status": "ok", "service": "akomagni-automate"}


@app.post("/rag/index")
async def index_directory_global(request: RAGIndexRequest) -> dict:
    """Indexe un dossier dans la mémoire globale (data/chroma)."""
    try:
        rag = RAGManager()
        count = await asyncio.to_thread(rag.add_to_global_knowledge, request.directory_path)
        return {"status": "success", "files_indexed": count, "target": "global"}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.post("/rag/index-project")
async def index_project_directory(request: RAGIndexRequest) -> dict:
    """Indexe un projet dans workspace_target/<project>/.db/ (indexation par projet)."""
    try:
        rag = RAGManager()
        count = await asyncio.to_thread(rag.index_project_directory, request.directory_path)
        return {"status": "success", "files_indexed": count, "target": "project"}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.get("/graph")
async def get_dependency_graph(directory: str = ".") -> dict:
    """Génère le graphe de dépendances du projet actuel."""
    try:
        from src.tools.dependency_graph import generate_dependency_graph
        graph_data = await asyncio.to_thread(generate_dependency_graph, directory)
        return graph_data
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


# ---------------------------------------------------------------------------
# Endpoints conversationnels (mode Agent — v2)
# ---------------------------------------------------------------------------


@app.post("/tasks/{task_id}/message")
async def send_message(task_id: str, body: UserMessageRequest) -> dict:
    """Envoie un message utilisateur au Planner en mode conversation.

    Fonctionne aussi pour envoyer des instructions de correction
    après le review (si l'état est AWAITING_USER_DECISION).
    """
    if orchestrator is None:
        raise HTTPException(status_code=503, detail="Orchestrateur non initialisé")
    result = await orchestrator.send_user_message(task_id, body.message)
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("error", "Erreur inconnue"))
    return result


@app.post("/tasks/{task_id}/validate")
async def validate_plan(task_id: str) -> dict:
    """L'user valide le plan proposé par le Planner → déclenche le Coder."""
    if orchestrator is None:
        raise HTTPException(status_code=503, detail="Orchestrateur non initialisé")
    result = await orchestrator.validate_plan(task_id)
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("error"))
    return result


@app.post("/tasks/{task_id}/approve")
async def approve_review(task_id: str) -> dict:
    """L'user approuve le review → finalise la tâche (DONE)."""
    if orchestrator is None:
        raise HTTPException(status_code=503, detail="Orchestrateur non initialisé")
    result = await orchestrator.approve_review(task_id)
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("error"))
    return result


@app.post("/tasks/{task_id}/correct")
async def correct_task(task_id: str, body: CorrectionRequest) -> dict:
    """L'user envoie des instructions de correction → retour au Planner."""
    if orchestrator is None:
        raise HTTPException(status_code=503, detail="Orchestrateur non initialisé")
    result = await orchestrator.send_user_message(task_id, body.instructions)
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("error"))
    return result


@app.post("/tasks/{task_id}/redo")
async def redo_task(task_id: str) -> dict:
    """Tout refaire depuis zéro — réinitialise la conversation."""
    if orchestrator is None:
        raise HTTPException(status_code=503, detail="Orchestrateur non initialisé")
    result = await orchestrator.redo_task(task_id)
    return result


@app.get("/tasks/{task_id}/state")
async def get_pipeline_state(task_id: str) -> dict:
    """Retourne l'état courant du pipeline pour une tâche Agent."""
    if orchestrator is None:
        raise HTTPException(status_code=503, detail="Orchestrateur non initialisé")
    state = orchestrator.get_pipeline_state(task_id)
    return {"task_id": task_id, "pipeline_state": state}


# ---------------------------------------------------------------------------
# WebSocket — Streaming de progression
# ---------------------------------------------------------------------------


@app.websocket("/ws/progress")
async def progress_websocket(websocket: WebSocket) -> None:
    """WebSocket pour recevoir les événements de progression en temps réel.

    L'UI se connecte à ce WebSocket et reçoit les mises à jour
    de chaque agent au fur et à mesure du traitement.
    """
    await ws_manager.connect(websocket)
    try:
        while True:
            # Garder la connexion active (attendre des messages du client)
            data = await websocket.receive_text()
            try:
                msg = json.loads(data)
                if msg.get("action") == "stop_generation":
                    if orchestrator and orchestrator._llm:
                        orchestrator._llm.stop_requested = True
                        logger.warning("Demande d'arrêt reçue via WebSocket.")
            except json.JSONDecodeError:
                # Le client peut envoyer des commandes brutes (ex: ping)
                if data == "ping":
                    await websocket.send_text('{"type": "pong"}')
    except WebSocketDisconnect:
        ws_manager.disconnect(websocket)
    except Exception as exc:
        logger.error(f"Erreur WebSocket : {exc}")
        ws_manager.disconnect(websocket)


# ---------------------------------------------------------------------------
# Point d'entrée
# ---------------------------------------------------------------------------


def start_server() -> None:
    """Lance le serveur FastAPI avec Uvicorn."""
    import uvicorn

    logger.info(f"Démarrage du serveur sur {settings.api_host}:{settings.api_port}")
    uvicorn.run(
        "src._legacy_backend.main:app",
        host=settings.api_host,
        port=settings.api_port,
        reload=False,
        log_level="info",
    )


if __name__ == "__main__":
    start_server()

