"""
Point d'entrée FastAPI — redirige vers src/backend/main.py pendant la période de transition.
Ce fichier sera le point d'entrée principal une fois src/backend/ supprimé.
"""
from src.backend.main import app, start_server

__all__ = ["app", "start_server"]
