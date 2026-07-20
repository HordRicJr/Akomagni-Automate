"""
RAG Manager (Retrieval-Augmented Generation)
Gère l'indexation de dossiers locaux et la recherche de contexte expert pour l'agent Coder.
Utilise ChromaDB avec persistance stricte sur le disque.
"""

from __future__ import annotations

import os
os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["TRANSFORMERS_OFFLINE"] = "1"

import glob
from pathlib import Path
from typing import List

from loguru import logger
import chromadb
from chromadb.utils.embedding_functions import SentenceTransformerEmbeddingFunction

class RAGManager:
    """Gestionnaire de base de connaissances locale."""
    
    _instance: RAGManager | None = None

    def __new__(cls) -> RAGManager:
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._initialized = False
        return cls._instance

    def __init__(self):
        if self._initialized:  # type: ignore
            return
            
        try:
            # Emplacement persistant strict
            # 1. Base globale : Akomagni Automate DB
            db_path = r"D:\Akomagni_Automate_DB"
            os.makedirs(db_path, exist_ok=True)
            
            self._client_global = chromadb.PersistentClient(path=db_path)
            
            # Fonction d'embedding légère et efficace
            self._embedding_function = SentenceTransformerEmbeddingFunction(
                model_name="all-MiniLM-L6-v2"
            )
            
            self._collection_global = self._client_global.get_or_create_collection(
                name="expert_knowledge",
                embedding_function=self._embedding_function,
                metadata={"hnsw:space": "cosine"}
            )
            
            # 2. Base locale de projet (initialisée à la demande ou si existante)
            self._client_project = None
            self._collection_project = None
            
            project_db_path = Path.cwd() / ".akomagni" / "chroma"
            if project_db_path.exists():
                self._init_project_db(str(Path.cwd()))
            
            self._initialized = True
            logger.info(f"RAG Manager initialisé (Global DB: {db_path}) — {self._collection_global.count()} chunks indexés.")
        except Exception as exc:
            logger.error(f"Erreur d'initialisation RAG Manager : {exc}")
            raise

    def _init_project_db(self, project_path: str):
        """Initialise la base ChromaDB locale du projet actuel."""
        try:
            from src.backend.core.config import settings
            project_db_path = Path(project_path) / ".akomagni" / "chroma"
            project_db_path.mkdir(parents=True, exist_ok=True)
            
            self._client_project = chromadb.PersistentClient(path=str(project_db_path))
            self._collection_project = self._client_project.get_or_create_collection(
                name="project_knowledge",
                embedding_function=self._embedding_function,
                metadata={"hnsw:space": "cosine"}
            )
            logger.info(f"RAG Manager: DB projet initialisée dans {project_db_path}")
        except Exception as e:
            logger.warning(f"Impossible d'initialiser la DB locale du projet : {e}")

    def add_directory_to_knowledge_base(self, directory_path: str) -> int:
        """
        Parcourt un dossier, découpe les fichiers de code/texte en chunks et les indexe.
        Retourne le nombre de fichiers traités.
        """
        target_dir = Path(directory_path)
        if not target_dir.exists() or not target_dir.is_dir():
            raise ValueError(f"Le dossier spécifié n'existe pas : {directory_path}")
            
        supported_extensions = {".py", ".js", ".ts", ".html", ".css", ".md", ".txt", ".json", ".pdf"}
        
        chunk_size = 2000  # ~500 tokens
        chunk_overlap = 200 # ~50 tokens
        
        docs_added = 0
        chunks = []
        metadatas = []
        ids = []
        
        for root, _, files in os.walk(target_dir):
            for file in files:
                file_path = Path(root) / file
                if file_path.suffix.lower() in supported_extensions:
                    try:
                        content = ""
                        if file_path.suffix.lower() == ".pdf":
                            try:
                                import PyPDF2
                                with open(file_path, "rb") as f:
                                    reader = PyPDF2.PdfReader(f)
                                    for page in reader.pages:
                                        extracted = page.extract_text()
                                        if extracted:
                                            content += extracted + "\n"
                            except ImportError:
                                logger.warning("PyPDF2 non installé. Fichier PDF ignoré.")
                                continue
                        else:
                            with open(file_path, "r", encoding="utf-8") as f:
                                content = f.read()
                        
                        if not content.strip():
                            continue
                            
                        # Chunking
                        start = 0
                        chunk_idx = 0
                        while start < len(content):
                            end = start + chunk_size
                            chunk = content[start:end]
                            
                            chunks.append(chunk)
                            metadatas.append({"source": str(file_path), "chunk": chunk_idx})
                            ids.append(f"{file_path}_{chunk_idx}")
                            
                            start += (chunk_size - chunk_overlap)
                            chunk_idx += 1
                            
                        docs_added += 1
                    except Exception as e:
                        logger.warning(f"Impossible de lire le fichier {file_path} : {e}")
        
        self._init_project_db(directory_path)
        
        if not self._collection_project:
            logger.error("Impossible d'indexer : la collection de projet n'est pas initialisée.")
            return 0
            
        if chunks:
            # On procède par lots si beaucoup de chunks
            batch_size = 100
            for i in range(0, len(chunks), batch_size):
                self._collection_project.add(
                    documents=chunks[i:i+batch_size],
                    metadatas=metadatas[i:i+batch_size],
                    ids=ids[i:i+batch_size]
                )
            logger.info(f"RAG: {docs_added} fichiers indexés en {len(chunks)} chunks dans la base projet.")
            
        return docs_added

    def search_knowledge(self, query: str, top_k: int = 3) -> List[str]:
        """Recherche dans la base de connaissances globale et celle du projet."""
        snippets = []
        
        # 1. Recherche Globale
        if self._collection_global and self._collection_global.count() > 0:
            try:
                results_global = self._collection_global.query(
                    query_texts=[query],
                    n_results=min(top_k, self._collection_global.count())
                )
                if results_global and results_global["documents"] and results_global["documents"][0]:
                    for idx, doc in enumerate(results_global["documents"][0]):
                        meta = results_global["metadatas"][0][idx]
                        source = meta.get("source", "Akomagni DB")
                        snippets.append(f"[GLOBAL] Source: {source}\n{doc}")
            except Exception as e:
                logger.error(f"Erreur recherche RAG global : {e}")

        # 2. Recherche Projet Local
        if self._collection_project and self._collection_project.count() > 0:
            try:
                results_local = self._collection_project.query(
                    query_texts=[query],
                    n_results=min(top_k, self._collection_project.count())
                )
                if results_local and results_local["documents"] and results_local["documents"][0]:
                    for idx, doc in enumerate(results_local["documents"][0]):
                        meta = results_local["metadatas"][0][idx]
                        source = meta.get("source", "Projet Local")
                        snippets.append(f"[PROJET] Source: {source}\n{doc}")
            except Exception as e:
                logger.error(f"Erreur recherche RAG projet : {e}")

        return snippets
