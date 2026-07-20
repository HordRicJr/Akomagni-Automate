"""
Mémoire d'état des tâches basée sur SQLite.

Gère le cycle de vie complet des tâches soumises par l'utilisateur :
création, mise à jour, requêtes de statut, et historique des étapes.
Fonctionne de manière 100% locale sans configuration externe.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any

from loguru import logger
from pydantic import BaseModel, Field

from src.backend.core.config import settings


# ---------------------------------------------------------------------------
# Énumérations et modèles de données
# ---------------------------------------------------------------------------


class TaskStatus(str, Enum):
    """Statuts possibles d'une tâche dans la file d'attente."""

    PENDING = "PENDING"         # En attente de traitement
    IN_PROGRESS = "IN_PROGRESS" # En cours de traitement par un agent
    SUCCESS = "SUCCESS"         # Terminée avec succès
    FAILED = "FAILED"           # Échouée après épuisement du circuit breaker
    CANCELLED = "CANCELLED"     # Annulée par l'utilisateur


class TaskRecord(BaseModel):
    """Représentation d'une tâche en base de données."""

    task_id: str
    user_prompt: str
    status: TaskStatus = TaskStatus.PENDING
    current_agent: str = ""
    retry_count: int = 0
    result: str = ""
    error_log: str = ""
    created_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    updated_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


class TaskStep(BaseModel):
    """Représente une étape individuelle dans le traitement d'une tâche."""

    step_id: int = 0
    task_id: str
    agent_name: str
    action: str
    input_data: str = ""
    output_data: str = ""
    status: str = "started"
    timestamp: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


# ---------------------------------------------------------------------------
# Gestionnaire SQLite (thread-safe)
# ---------------------------------------------------------------------------


class StateMemory:
    """Gestionnaire de la mémoire d'état SQLite.

    Thread-safe grâce à un verrou interne. Chaque méthode acquiert
    le verrou avant d'accéder à la base de données.

    Implémente le pattern Singleton.
    """

    _instance: StateMemory | None = None
    _lock: threading.Lock = threading.Lock()

    def __new__(cls) -> StateMemory:
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._initialized = False
        return cls._instance

    def __init__(self) -> None:
        """Initialise la base SQLite et crée les tables si nécessaire."""
        if self._initialized:  # type: ignore[has-type]
            return

        db_path = settings.data_dir / settings.sqlite_db_name
        db_path.parent.mkdir(parents=True, exist_ok=True)

        self._db_path: Path = db_path
        self._create_tables()
        self._initialized = True
        logger.info(f"SQLite initialisé — base : {self._db_path}")

    def _get_connection(self) -> sqlite3.Connection:
        """Crée une nouvelle connexion SQLite (thread-local)."""
        conn = sqlite3.connect(str(self._db_path), timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    def _create_tables(self) -> None:
        """Crée les tables si elles n'existent pas."""
        with self._lock:
            conn = self._get_connection()
            try:
                conn.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS tasks (
                        task_id       TEXT PRIMARY KEY,
                        user_prompt   TEXT NOT NULL,
                        status        TEXT NOT NULL DEFAULT 'PENDING',
                        current_agent TEXT DEFAULT '',
                        retry_count   INTEGER DEFAULT 0,
                        result        TEXT DEFAULT '',
                        error_log     TEXT DEFAULT '',
                        created_at    TEXT NOT NULL,
                        updated_at    TEXT NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS task_steps (
                        step_id     INTEGER PRIMARY KEY AUTOINCREMENT,
                        task_id     TEXT NOT NULL,
                        agent_name  TEXT NOT NULL,
                        action      TEXT NOT NULL,
                        input_data  TEXT DEFAULT '',
                        output_data TEXT DEFAULT '',
                        status      TEXT DEFAULT 'started',
                        timestamp   TEXT NOT NULL,
                        FOREIGN KEY (task_id) REFERENCES tasks(task_id)
                    );

                    CREATE INDEX IF NOT EXISTS idx_tasks_status
                        ON tasks(status);
                    CREATE INDEX IF NOT EXISTS idx_steps_task_id
                        ON task_steps(task_id);
                    """
                )
                conn.commit()
            except Exception as exc:
                logger.error(f"Erreur lors de la création des tables SQLite : {exc}")
                raise
            finally:
                conn.close()

    # --- CRUD Tâches ---

    def create_task(self, task: TaskRecord) -> TaskRecord:
        """Crée une nouvelle tâche dans la base de données.

        Args:
            task: L'enregistrement de tâche à créer.

        Returns:
            L'enregistrement de tâche créé.
        """
        with self._lock:
            conn = self._get_connection()
            try:
                conn.execute(
                    """
                    INSERT INTO tasks (task_id, user_prompt, status, current_agent,
                                       retry_count, result, error_log, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        task.task_id,
                        task.user_prompt,
                        task.status.value,
                        task.current_agent,
                        task.retry_count,
                        task.result,
                        task.error_log,
                        task.created_at,
                        task.updated_at,
                    ),
                )
                conn.commit()
                logger.info(f"Tâche créée : {task.task_id}")
                return task
            except Exception as exc:
                logger.error(f"Erreur lors de la création de la tâche : {exc}")
                raise
            finally:
                conn.close()

    def get_task(self, task_id: str) -> TaskRecord | None:
        """Récupère une tâche par son ID.

        Args:
            task_id: L'identifiant unique de la tâche.

        Returns:
            L'enregistrement de tâche ou None si introuvable.
        """
        with self._lock:
            conn = self._get_connection()
            try:
                row = conn.execute(
                    "SELECT * FROM tasks WHERE task_id = ?", (task_id,)
                ).fetchone()
                if row:
                    return TaskRecord(**dict(row))
                return None
            except Exception as exc:
                logger.error(f"Erreur lors de la récupération de la tâche : {exc}")
                return None
            finally:
                conn.close()

    def update_task(self, task_id: str, **updates: Any) -> TaskRecord | None:
        """Met à jour une tâche existante.

        Args:
            task_id: L'identifiant de la tâche à mettre à jour.
            **updates: Champs à modifier (ex: status='IN_PROGRESS').

        Returns:
            L'enregistrement mis à jour ou None si introuvable.
        """
        updates["updated_at"] = datetime.now(timezone.utc).isoformat()

        set_clause = ", ".join(f"{key} = ?" for key in updates)
        values = [
            v.value if isinstance(v, Enum) else v for v in updates.values()
        ]
        values.append(task_id)

        with self._lock:
            conn = self._get_connection()
            try:
                conn.execute(
                    f"UPDATE tasks SET {set_clause} WHERE task_id = ?",
                    values,
                )
                conn.commit()
                logger.debug(f"Tâche {task_id} mise à jour : {list(updates.keys())}")
            except Exception as exc:
                logger.error(f"Erreur lors de la mise à jour de la tâche : {exc}")
                raise
            finally:
                conn.close()

        return self.get_task(task_id)

    def get_pending_tasks(self) -> list[TaskRecord]:
        """Récupère toutes les tâches en attente (FIFO).

        Returns:
            Liste des tâches en attente, ordonnées par date de création.
        """
        with self._lock:
            conn = self._get_connection()
            try:
                rows = conn.execute(
                    "SELECT * FROM tasks WHERE status = ? ORDER BY created_at ASC",
                    (TaskStatus.PENDING.value,),
                ).fetchall()
                return [TaskRecord(**dict(row)) for row in rows]
            except Exception as exc:
                logger.error(f"Erreur lors de la récupération des tâches : {exc}")
                return []
            finally:
                conn.close()

    def get_all_tasks(self) -> list[TaskRecord]:
        """Récupère toutes les tâches, ordonnées par date de création desc.

        Returns:
            Liste de toutes les tâches.
        """
        with self._lock:
            conn = self._get_connection()
            try:
                rows = conn.execute(
                    "SELECT * FROM tasks ORDER BY created_at DESC"
                ).fetchall()
                return [TaskRecord(**dict(row)) for row in rows]
            except Exception as exc:
                logger.error(f"Erreur lors de la récupération des tâches : {exc}")
                return []
            finally:
                conn.close()

    # --- CRUD Étapes ---

    def add_step(self, step: TaskStep) -> TaskStep:
        """Ajoute une étape de traitement à une tâche.

        Args:
            step: L'étape à enregistrer.

        Returns:
            L'étape créée avec son step_id auto-généré.
        """
        with self._lock:
            conn = self._get_connection()
            try:
                cursor = conn.execute(
                    """
                    INSERT INTO task_steps (task_id, agent_name, action,
                                            input_data, output_data, status, timestamp)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        step.task_id,
                        step.agent_name,
                        step.action,
                        step.input_data,
                        step.output_data,
                        step.status,
                        step.timestamp,
                    ),
                )
                conn.commit()
                step.step_id = cursor.lastrowid or 0
                logger.debug(
                    f"Étape ajoutée : tâche={step.task_id}, agent={step.agent_name}, "
                    f"action={step.action}"
                )
                return step
            except Exception as exc:
                logger.error(f"Erreur lors de l'ajout de l'étape : {exc}")
                raise
            finally:
                conn.close()

    def get_task_steps(self, task_id: str) -> list[TaskStep]:
        """Récupère toutes les étapes d'une tâche.

        Args:
            task_id: L'identifiant de la tâche.

        Returns:
            Liste des étapes ordonnées chronologiquement.
        """
        with self._lock:
            conn = self._get_connection()
            try:
                rows = conn.execute(
                    "SELECT * FROM task_steps WHERE task_id = ? ORDER BY step_id ASC",
                    (task_id,),
                ).fetchall()
                return [TaskStep(**dict(row)) for row in rows]
            except Exception as exc:
                logger.error(f"Erreur lors de la récupération des étapes : {exc}")
                return []
            finally:
                conn.close()

    def update_step(self, step_id: int, **updates: Any) -> None:
        """Met à jour une étape existante.

        Args:
            step_id: L'identifiant de l'étape.
            **updates: Champs à modifier.
        """
        set_clause = ", ".join(f"{key} = ?" for key in updates)
        values = list(updates.values())
        values.append(step_id)

        with self._lock:
            conn = self._get_connection()
            try:
                conn.execute(
                    f"UPDATE task_steps SET {set_clause} WHERE step_id = ?",
                    values,
                )
                conn.commit()
            except Exception as exc:
                logger.error(f"Erreur lors de la mise à jour de l'étape : {exc}")
                raise
            finally:
                conn.close()
