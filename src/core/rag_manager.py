"""
RAG Manager (Retrieval-Augmented Generation) — Dual Mode.

Deux bases ChromaDB distinctes :
1. Mémoire globale (data/chroma)     — Connaissances persistantes toutes sessions.
2. Indexation par projet             — Stockée dans workspace_target/<project>/.db/
   Initialisée à la demande via index_project_directory().

Utilise ChromaDB avec persistance stricte sur le disque.
100% offline — aucune requête réseau.
"""

from __future__ import annotations

import os
os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["TRANSFORMERS_OFFLINE"] = "1"

from pathlib import Path
from typing import List

from loguru import logger
import chromadb
from chromadb.utils.embedding_functions import SentenceTransformerEmbeddingFunction

from src.core.config import settings
from src.utils.paths import Paths


class RAGManager:
    """Gestionnaire de base de connaissances locale — Singleton dual-mode."""

    _instance: RAGManager | None = None

    def __new__(cls) -> RAGManager:
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._initialized = False
        return cls._instance

    def __init__(self) -> None:
        if self._initialized:  # type: ignore[has-type]
            return

        try:
            # --- 1. Base globale : data/chroma (mémoire inter-sessions) ---
            global_db_path = Paths.chroma_path
            global_db_path.mkdir(parents=True, exist_ok=True)

            self._embedding_function = SentenceTransformerEmbeddingFunction(
                model_name="all-MiniLM-L6-v2"
            )

            self._client_global = chromadb.PersistentClient(path=str(global_db_path))
            self._collection_global = self._client_global.get_or_create_collection(
                name="expert_knowledge",
                embedding_function=self._embedding_function,
                metadata={"hnsw:space": "cosine"},
            )

            # --- 2. Base projet : initialisée à la demande ---
            self._client_project: chromadb.PersistentClient | None = None
            self._collection_project = None
            self._current_project_path: str = ""

            self._initialized = True
            logger.info(
                f"RAG Manager initialisé — Global DB: {global_db_path} "
                f"({self._collection_global.count()} chunks)"
            )
        except Exception as exc:
            logger.error(f"Erreur d'initialisation RAG Manager : {exc}")
            raise

    # ---------------------------------------------------------------------------
    # Base projet — dans workspace_target/<project>/.db/
    # ---------------------------------------------------------------------------

    def init_project_db(self, project_path: str) -> None:
        """Initialise (ou bascule vers) la ChromaDB locale d'un projet.

        La base est stockée dans workspace_target/<project_name>/.db/
        pour rester dans le bac à sable et ne pas polluer le projet source.

        Args:
            project_path: Chemin absolu du dossier projet à indexer.
        """
        if project_path == self._current_project_path and self._collection_project is not None:
            logger.debug("RAG: DB projet déjà initialisée pour ce chemin.")
            return

        try:
            project_name = Path(project_path).name
            # Stocker la DB dans workspace_target/<project_name>/.db/
            project_db_path = Paths.workspace_target / project_name / ".db"
            project_db_path.mkdir(parents=True, exist_ok=True)

            self._client_project = chromadb.PersistentClient(path=str(project_db_path))
            self._collection_project = self._client_project.get_or_create_collection(
                name="project_knowledge",
                embedding_function=self._embedding_function,
                metadata={"hnsw:space": "cosine"},
            )
            self._current_project_path = project_path

            logger.info(
                f"RAG: DB projet initialisée dans {project_db_path} "
                f"({self._collection_project.count()} chunks existants)"
            )
        except Exception as exc:
            logger.warning(f"Impossible d'initialiser la DB projet : {exc}")
            self._collection_project = None

    # ---------------------------------------------------------------------------
    # Indexation
    # ---------------------------------------------------------------------------

    def index_project_directory(self, path: str) -> int:
        """Indexe un dossier de projet ou un fichier dans la base ChromaDB du projet.

        Parcourt récursivement le dossier (ou lit le fichier), découpe en chunks
        et les stocke dans workspace_target/<project>/.db/.

        Args:
            path: Chemin absolu du dossier ou fichier à indexer.

        Returns:
            Nombre de fichiers indexés.
        """
        target_path = Path(path)
        if not target_path.exists():
            raise ValueError(f"Chemin introuvable : {path}")

        # Pour un fichier, on initialise la DB dans son dossier parent
        db_dir = target_path.parent if target_path.is_file() else target_path

        # Initialiser (ou basculer vers) la DB projet
        self.init_project_db(str(db_dir))

        if not self._collection_project:
            logger.error("Indexation impossible : collection projet non initialisée.")
            return 0

        supported_extensions = {
            ".py", ".js", ".ts", ".html", ".css", ".md",
            ".txt", ".json", ".yaml", ".yml", ".toml",
        }
        chunk_size = 2000    # ~500 tokens
        chunk_overlap = 200  # ~50 tokens

        docs_added = 0
        chunks: list[str] = []
        metadatas: list[dict] = []
        ids: list[str] = []

        if target_path.is_file():
            files_to_index = [target_path]
        else:
            files_to_index = []
            for root, dirs, files in os.walk(target_path):
                # Ignorer les dossiers systèmes et caches
                dirs[:] = [
                    d for d in dirs
                    if d not in {"__pycache__", ".git", "node_modules", ".venv", "venv", ".db"}
                ]
                for file in files:
                    files_to_index.append(Path(root) / file)

        for file_path in files_to_index:
            if file_path.suffix.lower() not in supported_extensions:
                continue
            try:
                content = file_path.read_text(encoding="utf-8", errors="ignore")
                if not content.strip():
                    continue

                start = 0
                chunk_idx = 0
                while start < len(content):
                    chunk = content[start : start + chunk_size]
                    chunks.append(chunk)
                    metadatas.append({
                        "source": str(file_path),
                        "chunk": chunk_idx,
                        "project": db_dir.name,
                    })
                    ids.append(f"{file_path}_{chunk_idx}")
                    start += chunk_size - chunk_overlap
                    chunk_idx += 1

                docs_added += 1
            except Exception as exc:
                logger.warning(f"Impossible de lire {file_path} : {exc}")

        if chunks:
            batch_size = 100
            for i in range(0, len(chunks), batch_size):
                self._collection_project.add(
                    documents=chunks[i : i + batch_size],
                    metadatas=metadatas[i : i + batch_size],
                    ids=ids[i : i + batch_size],
                )
            logger.info(
                f"RAG: {docs_added} fichiers indexés ({len(chunks)} chunks) "
                f"dans workspace_target/{db_dir.name}/.db/"
            )

        return docs_added

    # ---------------------------------------------------------------------------
    # Mémoire globale (knowledge base experte)
    # ---------------------------------------------------------------------------

    def add_to_global_knowledge(self, path: str) -> int:
        """Indexe un dossier ou un fichier dans la base globale (data/chroma).

        Utilisé pour les règles, bonnes pratiques, documentation persistante.

        Args:
            path: Chemin absolu du dossier ou fichier à indexer.

        Returns:
            Nombre de fichiers indexés.
        """
        target_path = Path(path)
        if not target_path.exists():
            raise ValueError(f"Chemin introuvable : {path}")

        supported_extensions = {".py", ".js", ".ts", ".md", ".txt", ".json"}
        chunk_size = 2000
        chunk_overlap = 200

        docs_added = 0
        chunks: list[str] = []
        metadatas: list[dict] = []
        ids: list[str] = []

        if target_path.is_file():
            files_to_index = [target_path]
        else:
            files_to_index = []
            for root, dirs, files in os.walk(target_path):
                dirs[:] = [d for d in dirs if d not in {"__pycache__", ".git", "node_modules"}]
                for file in files:
                    files_to_index.append(Path(root) / file)

        for file_path in files_to_index:
            if file_path.suffix.lower() not in supported_extensions:
                continue
            try:
                content = file_path.read_text(encoding="utf-8", errors="ignore")
                if not content.strip():
                    continue
                start = 0
                chunk_idx = 0
                while start < len(content):
                    chunk = content[start : start + chunk_size]
                    chunks.append(chunk)
                    metadatas.append({"source": str(file_path), "chunk": chunk_idx})
                    ids.append(f"global_{file_path}_{chunk_idx}")
                    start += chunk_size - chunk_overlap
                    chunk_idx += 1
                docs_added += 1
            except Exception as exc:
                logger.warning(f"Impossible de lire {file_path} : {exc}")

        if chunks:
            batch_size = 100
            for i in range(0, len(chunks), batch_size):
                self._collection_global.add(
                    documents=chunks[i : i + batch_size],
                    metadatas=metadatas[i : i + batch_size],
                    ids=ids[i : i + batch_size],
                )
            logger.info(f"RAG Global: {docs_added} fichiers indexés dans data/chroma")

        return docs_added

    # ---------------------------------------------------------------------------
    # Recherche (appelée par le CoderAgent)
    # ---------------------------------------------------------------------------

    def search_knowledge(self, query: str, top_k: int = 3) -> List[str]:
        """Recherche dans les deux bases de connaissances.

        Priorité : base projet > base globale.

        Args:
            query: Requête en langage naturel.
            top_k: Nombre de résultats maximum par base.

        Returns:
            Liste de snippets textuels pertinents.
        """
        snippets: list[str] = []

        # 1. Base globale
        if self._collection_global and self._collection_global.count() > 0:
            try:
                results = self._collection_global.query(
                    query_texts=[query],
                    n_results=min(top_k, self._collection_global.count()),
                )
                if results and results["documents"] and results["documents"][0]:
                    for idx, doc in enumerate(results["documents"][0]):
                        source = results["metadatas"][0][idx].get("source", "Global DB")
                        snippets.append(f"[GLOBAL] Source: {source}\n{doc}")
            except Exception as exc:
                logger.error(f"Erreur recherche RAG global : {exc}")

        # 2. Base projet (prioritaire)
        if self._collection_project and self._collection_project.count() > 0:
            try:
                results = self._collection_project.query(
                    query_texts=[query],
                    n_results=min(top_k, self._collection_project.count()),
                )
                if results and results["documents"] and results["documents"][0]:
                    for idx, doc in enumerate(results["documents"][0]):
                        source = results["metadatas"][0][idx].get("source", "Projet Local")
                        snippets.append(f"[PROJET] Source: {source}\n{doc}")
            except Exception as exc:
                logger.error(f"Erreur recherche RAG projet : {exc}")

        return snippets

    # ---------------------------------------------------------------------------
    # Rétro-compatibilité (ancienne API)
    # ---------------------------------------------------------------------------

    def add_directory_to_knowledge_base(self, directory_path: str) -> int:
        """Alias rétro-compatible — redirige vers index_project_directory()."""
        return self.index_project_directory(directory_path)
