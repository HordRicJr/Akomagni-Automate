"""
Mémoire vectorielle basée sur ChromaDB.

Stocke et recherche les informations contextuelles des agents :
- Logs d'erreurs passés (pour éviter de répéter les mêmes erreurs).
- Documentation lue et résumée.
- Contexte des requêtes utilisateur.

Utilise l'embedding par défaut de ChromaDB (all-MiniLM-L6-v2) pour
rester 100% local sans dépendance à un service externe.
"""

from __future__ import annotations

import sys
from datetime import datetime, timezone
from typing import Any

from loguru import logger
from pydantic import BaseModel, Field

try:
    import chromadb
    from chromadb.config import Settings as ChromaSettings
except ImportError:
    logger.error("chromadb n'est pas installé. Exécutez : pip install chromadb")
    sys.exit(1)

from src.backend.core.config import settings


# ---------------------------------------------------------------------------
# Modèles de données
# ---------------------------------------------------------------------------


class MemoryEntry(BaseModel):
    """Représente une entrée à stocker dans la mémoire vectorielle."""

    content: str = Field(..., description="Contenu textuel à mémoriser")
    source: str = Field(
        ..., description="Source de l'information (ex: 'agent_coder', 'user', 'error_log')"
    )
    task_id: str = Field(default="", description="ID de la tâche associée")
    entry_type: str = Field(
        default="context",
        description="Type d'entrée : 'context', 'error', 'documentation', 'solution'",
    )
    metadata: dict[str, Any] = Field(
        default_factory=dict, description="Métadonnées supplémentaires"
    )


class SearchResult(BaseModel):
    """Résultat d'une recherche dans la mémoire vectorielle."""

    content: str
    source: str
    distance: float = Field(description="Distance cosinus (plus petit = plus pertinent)")
    metadata: dict[str, Any] = Field(default_factory=dict)


# ---------------------------------------------------------------------------
# Service de mémoire vectorielle
# ---------------------------------------------------------------------------


class VectorMemory:
    """Gestionnaire de la mémoire vectorielle ChromaDB.

    Implémente le pattern Singleton pour garantir une seule instance
    de la connexion ChromaDB dans toute l'application.
    """

    _instance: VectorMemory | None = None

    def __new__(cls) -> VectorMemory:
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._initialized = False
        return cls._instance

    def __init__(self) -> None:
        """Initialise la connexion ChromaDB si pas déjà fait."""
        if self._initialized:  # type: ignore[has-type]
            return

        try:
            persist_dir = str(settings.data_dir / "chroma")
            self._client = chromadb.Client(
                ChromaSettings(
                    anonymized_telemetry=False,
                    persist_directory=persist_dir,
                    is_persistent=True,
                )
            )
            self._collection = self._client.get_or_create_collection(
                name=settings.chroma_collection_name,
                metadata={"hnsw:space": "cosine"},
            )
            self._initialized = True
            logger.info(
                f"ChromaDB initialisé — collection '{settings.chroma_collection_name}' "
                f"({self._collection.count()} entrées existantes)"
            )
        except Exception as exc:
            logger.error(f"Erreur lors de l'initialisation de ChromaDB : {exc}")
            raise

    def add(self, entry: MemoryEntry) -> str:
        """Ajoute une entrée dans la mémoire vectorielle.

        Args:
            entry: L'entrée à stocker.

        Returns:
            L'ID unique de l'entrée créée.
        """
        entry_id = f"{entry.source}_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S_%f')}"

        metadata = {
            "source": entry.source,
            "task_id": entry.task_id,
            "entry_type": entry.entry_type,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            **{k: str(v) for k, v in entry.metadata.items()},
        }

        try:
            self._collection.add(
                ids=[entry_id],
                documents=[entry.content],
                metadatas=[metadata],
            )
            logger.debug(f"Mémoire ajoutée : [{entry.entry_type}] {entry_id}")
            return entry_id
        except Exception as exc:
            logger.error(f"Erreur lors de l'ajout en mémoire : {exc}")
            raise

    def search(
        self,
        query: str,
        n_results: int = 5,
        entry_type: str | None = None,
        task_id: str | None = None,
    ) -> list[SearchResult]:
        """Recherche sémantique dans la mémoire vectorielle.

        Args:
            query: Texte de la requête de recherche.
            n_results: Nombre maximum de résultats à retourner.
            entry_type: Filtre optionnel sur le type d'entrée.
            task_id: Filtre optionnel sur l'ID de la tâche.

        Returns:
            Liste de résultats ordonnés par pertinence (distance croissante).
        """
        where_filter: dict[str, Any] | None = None

        # Construire le filtre
        conditions: list[dict[str, Any]] = []
        if entry_type:
            conditions.append({"entry_type": {"$eq": entry_type}})
        if task_id:
            conditions.append({"task_id": {"$eq": task_id}})

        if len(conditions) == 1:
            where_filter = conditions[0]
        elif len(conditions) > 1:
            where_filter = {"$and": conditions}

        try:
            results = self._collection.query(
                query_texts=[query],
                n_results=min(n_results, self._collection.count() or 1),
                where=where_filter,
            )

            search_results: list[SearchResult] = []
            if results and results["documents"] and results["documents"][0]:
                for i, doc in enumerate(results["documents"][0]):
                    meta = results["metadatas"][0][i] if results["metadatas"] else {}
                    distance = (
                        results["distances"][0][i] if results["distances"] else 1.0
                    )
                    search_results.append(
                        SearchResult(
                            content=doc,
                            source=meta.get("source", "unknown"),
                            distance=distance,
                            metadata=meta,
                        )
                    )

            logger.debug(
                f"Recherche mémoire '{query[:50]}...' → {len(search_results)} résultats"
            )
            return search_results

        except Exception as exc:
            logger.error(f"Erreur lors de la recherche en mémoire : {exc}")
            return []

    def get_past_errors(self, context: str, n_results: int = 3) -> list[SearchResult]:
        """Raccourci pour chercher les erreurs passées similaires.

        Utilisé par les agents avant chaque action critique pour
        implémenter la stratégie anti-hallucination.

        Args:
            context: Description du contexte actuel.
            n_results: Nombre de résultats.

        Returns:
            Liste des erreurs passées pertinentes.
        """
        return self.search(
            query=context,
            n_results=n_results,
            entry_type="error",
        )

    def count(self) -> int:
        """Retourne le nombre total d'entrées en mémoire."""
        return self._collection.count()

    def clear(self) -> None:
        """Vide entièrement la collection. Usage : debug/reset uniquement."""
        try:
            self._client.delete_collection(settings.chroma_collection_name)
            self._collection = self._client.get_or_create_collection(
                name=settings.chroma_collection_name,
                metadata={"hnsw:space": "cosine"},
            )
            logger.warning("Mémoire vectorielle vidée.")
        except Exception as exc:
            logger.error(f"Erreur lors du vidage de la mémoire : {exc}")
            raise
