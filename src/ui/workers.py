# -*- coding: utf-8 -*-
"""
Workers QThread pour la communication asynchrone entre l'UI et le backend.

Garantit que l'interface PySide6 ne se fige jamais en exÃ©cutant
toutes les opÃ©rations rÃ©seau/lourdes dans des threads sÃ©parÃ©s.
Communication via le systÃ¨me de signaux/slots de Qt.
"""

from __future__ import annotations

import json
from typing import Any

from loguru import logger
from PySide6.QtCore import QObject, QThread, Signal, Slot

import httpx


# ---------------------------------------------------------------------------
# Worker : Soumission de tÃ¢che
# ---------------------------------------------------------------------------


class TaskSubmitWorker(QObject):
    """Worker pour soumettre une tÃ¢che au backend FastAPI.

    Tourne dans un QThread sÃ©parÃ©. Ã‰met des signaux Qt
    pour communiquer le rÃ©sultat Ã  l'UI sans la bloquer.
    """

    # Signaux
    finished = Signal(dict)    # Ã‰mis avec la rÃ©ponse du backend
    error = Signal(str)        # Ã‰mis en cas d'erreur

    def __init__(self, api_url: str, prompt: str, use_rag: bool = False, mode: str = "agent", workspace_dir: str = "") -> None:
        """Initialise le worker.

        Args:
            api_url: URL de base du backend FastAPI.
            prompt: Le prompt utilisateur à soumettre.
            use_rag: Activer la recherche documentaire RAG.
            mode: Mode d'utilisation (ask, edit, agent).
            workspace_dir: Chemin du dossier cible.
        """
        super().__init__()
        self._api_url = api_url
        self._prompt = prompt
        self._use_rag = use_rag
        self._mode = mode
        self._workspace_dir = workspace_dir

    @Slot()
    def run(self) -> None:
        """ExÃ©cute la soumission de la tÃ¢che (appelÃ© dans le QThread)."""
        try:
            with httpx.Client(timeout=30.0) as client:
                response = client.post(
                    f"{self._api_url}/tasks",
                    json={"prompt": self._prompt, "use_rag": self._use_rag, "mode": self._mode, "workspace_dir": self._workspace_dir},
                )
                response.raise_for_status()
                data = response.json()
                self.finished.emit(data)
                logger.debug(f"TÃ¢che soumise avec succÃ¨s : {data.get('task_id', 'N/A')}")

        except httpx.HTTPStatusError as exc:
            error_msg = f"Erreur HTTP {exc.response.status_code} : {exc.response.text}"
            logger.error(error_msg)
            self.error.emit(error_msg)
        except httpx.ConnectError:
            error_msg = (
                "Impossible de se connecter au backend. "
                "VÃ©rifiez que le serveur FastAPI est dÃ©marrÃ©."
            )
            logger.error(error_msg)
            self.error.emit(error_msg)
        except Exception as exc:
            error_msg = f"Erreur inattendue : {exc}"
            logger.error(error_msg)
            self.error.emit(error_msg)


# ---------------------------------------------------------------------------
# Worker : WebSocket pour les Ã©vÃ©nements de progression
# ---------------------------------------------------------------------------


class ProgressWebSocketWorker(QObject):
    """Worker pour Ã©couter les Ã©vÃ©nements de progression via WebSocket.

    Maintient une connexion WebSocket persistante avec le backend
    et Ã©met des signaux Qt pour chaque Ã©vÃ©nement reÃ§u.
    """

    # Signaux
    progress_received = Signal(dict)   # Ã‰vÃ©nement de progression reÃ§u
    connected = Signal()               # Connexion WebSocket Ã©tablie
    disconnected = Signal()            # Connexion WebSocket perdue
    error = Signal(str)                # Erreur de connexion

    def __init__(self, ws_url: str) -> None:
        """Initialise le worker WebSocket.

        Args:
            ws_url: URL WebSocket du backend (ex: ws://127.0.0.1:8420/ws/progress).
        """
        super().__init__()
        self._ws_url = ws_url
        self._running = True
        self._ws = None

    @Slot()
    def run(self) -> None:
        """Boucle de connexion WebSocket (appelÃ©e dans le QThread).

        Se reconnecte automatiquement en cas de dÃ©connexion.
        """
        import time

        while self._running:
            try:
                self._connect_and_listen()
            except Exception as exc:
                if self._running:
                    logger.warning(f"WebSocket dÃ©connectÃ© : {exc}. Reconnexion dans 3s...")
                    self.disconnected.emit()
                    time.sleep(3)

    def _connect_and_listen(self) -> None:
        """Ã‰tablit la connexion WebSocket et Ã©coute les messages."""
        try:
            import websockets.sync.client as ws_sync

            with ws_sync.connect(self._ws_url, ping_interval=None, ping_timeout=None) as ws:
                self._ws = ws
                self.connected.emit()
                logger.info("WebSocket connectÃ© au backend.")

                while self._running:
                    try:
                        message = ws.recv(timeout=5)
                        if message:
                            data = json.loads(message)
                            self.progress_received.emit(data)
                    except TimeoutError:
                        # Envoyer un ping pour garder la connexion active
                        try:
                            ws.send("ping")
                        except Exception:
                            break
                    except Exception as exc:
                        if self._running:
                            logger.warning(f"Erreur WebSocket recv : {exc}")
                        break
            self._ws = None

        except ImportError:
            # Fallback : polling HTTP si websockets n'est pas disponible
            logger.warning(
                "Le package 'websockets' n'est pas disponible. "
                "Utilisation du polling HTTP comme fallback."
            )
            self._poll_fallback()
        except Exception as exc:
            raise

    def _poll_fallback(self) -> None:
        """Fallback : polling HTTP pour les tÃ¢ches si WebSocket indisponible."""
        import time

        base_url = self._ws_url.replace("ws://", "http://").replace("/ws/progress", "")
        self.connected.emit()

        while self._running:
            try:
                with httpx.Client(timeout=5.0) as client:
                    response = client.get(f"{base_url}/tasks")
                    if response.status_code == 200:
                        tasks = response.json()
                        for task in tasks:
                            if task.get("status") == "IN_PROGRESS":
                                self.progress_received.emit({
                                    "task_id": task.get("task_id", ""),
                                    "agent_name": task.get("current_agent", ""),
                                    "message": f"En cours : {task.get('current_agent', '')}",
                                    "progress": 0.5,
                                    "is_final": False,
                                })
            except Exception:
                pass
            time.sleep(2)

    def stop(self) -> None:
        """ArrÃªte le worker WebSocket."""
        self._running = False
        logger.debug("ProgressWebSocketWorker arrÃªtÃ©.")

    @Slot(str)
    def send_message(self, message: str) -> None:
        """Envoie un message via la connexion WebSocket active."""
        if self._ws:
            try:
                self._ws.send(message)
            except Exception as exc:
                logger.error(f"Erreur d'envoi WebSocket: {exc}")


# ---------------------------------------------------------------------------
# Helper : Gestion propre des QThread
# ---------------------------------------------------------------------------


def create_worker_thread(worker: QObject) -> tuple[QThread, QObject]:
    """CrÃ©e un QThread et y dÃ©place un worker.

    Pattern recommandÃ© par Qt pour les opÃ©rations en arriÃ¨re-plan.

    Args:
        worker: L'objet worker Ã  exÃ©cuter dans le thread.

    Returns:
        Tuple (thread, worker) â€” le thread doit Ãªtre dÃ©marrÃ© manuellement.
    """
    thread = QThread()
    worker.moveToThread(thread)
    thread.started.connect(worker.run)
    return thread, worker
class RAGIndexWorker(QObject):
    finished = Signal(dict)
    error = Signal(str)

    def __init__(self, api_url: str, directory_path: str, endpoint: str = "/rag/index") -> None:
        super().__init__()
        self._api_url = api_url
        self._directory_path = directory_path
        self._endpoint = endpoint

    @Slot()
    def run(self) -> None:
        try:
            with httpx.Client(timeout=None) as client:  # Long timeout for indexing
                response = client.post(
                    f"{self._api_url}{self._endpoint}",
                    json={"directory_path": self._directory_path},
                )
                response.raise_for_status()
                data = response.json()
                self.finished.emit(data)
                logger.debug(f"Indexation terminee avec succes: {data}")
        except Exception as exc:
            logger.error(f"Erreur d'indexation: {exc}")
            self.error.emit(str(exc))


# ---------------------------------------------------------------------------
# Worker : Actions sur une tâche (Conversation, Validation, etc.)
# ---------------------------------------------------------------------------

class TaskActionWorker(QObject):
    """Worker pour envoyer des actions (message, validate, approve) à une tâche."""
    finished = Signal(dict)
    error = Signal(str)

    def __init__(self, api_url: str, task_id: str, action: str, payload: dict = None) -> None:
        """
        Args:
            action: 'message', 'validate', 'approve', 'correct', 'redo'
        """
        super().__init__()
        self._api_url = api_url
        self._task_id = task_id
        self._action = action
        self._payload = payload or {}

    @Slot()
    def run(self) -> None:
        try:
            url = f"{self._api_url}/tasks/{self._task_id}/{self._action}"
            with httpx.Client(timeout=60.0) as client:
                if self._payload:
                    response = client.post(url, json=self._payload)
                else:
                    response = client.post(url)
                    
                response.raise_for_status()
                self.finished.emit(response.json())
                logger.debug(f"Action {self._action} sur {self._task_id} réussie.")
        except Exception as exc:
            error_msg = f"Erreur action {self._action}: {exc}"
            logger.error(error_msg)
            self.error.emit(error_msg)


