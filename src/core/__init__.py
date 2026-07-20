"""Package core — Moteur principal d'Akomagni Automate.

Contient :
- config      : Configuration globale (settings)
- llm_manager : Gestionnaire singleton des modèles GGUF
- rag_manager  : RAG dual-mode (mémoire globale + indexation par projet)
"""

from src.core.config import settings
from src.core.llm_manager import LLMManager, LLMResponse

__all__ = ["settings", "LLMManager", "LLMResponse"]
