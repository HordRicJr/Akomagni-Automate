import ast
import os
from pathlib import Path

def generate_dependency_graph(directory: str) -> dict:
    """Analyse les fichiers Python d'un dossier et génère un graphe de dépendances."""
    nodes = []
    edges = []
    
    target_dir = Path(directory)
    if not target_dir.exists() or not target_dir.is_dir():
        return {"nodes": [], "edges": []}
        
    modules = {}
    
    # 1. Identifier tous les modules locaux
    for root, _, files in os.walk(target_dir):
        for file in files:
            if file.endswith(".py"):
                file_path = Path(root) / file
                try:
                    rel_path = file_path.relative_to(target_dir)
                    module_name = str(rel_path).replace("\\", ".").replace("/", ".")[:-3]
                    if module_name.endswith(".__init__"):
                        module_name = module_name[:-9]
                    
                    modules[module_name] = str(rel_path)
                    nodes.append({
                        "data": {
                            "id": module_name,
                            "label": module_name.split(".")[-1],
                            "type": "local"
                        }
                    })
                except Exception:
                    pass
                    
    # 2. Analyser les imports
    for module_name, rel_path in modules.items():
        file_path = target_dir / rel_path
        try:
            with open(file_path, "r", encoding="utf-8") as f:
                tree = ast.parse(f.read(), filename=str(file_path))
                
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        target = alias.name
                        if target in modules:
                            edges.append({
                                "data": {
                                    "source": module_name,
                                    "target": target
                                }
                            })
                elif isinstance(node, ast.ImportFrom):
                    if node.module:
                        target = node.module
                        # Check if it's a relative import (level > 0)
                        if node.level > 0:
                            parts = module_name.split(".")
                            base = ".".join(parts[:-node.level])
                            if base:
                                target = f"{base}.{target}" if target else base
                                
                        if target in modules:
                            edges.append({
                                "data": {
                                    "source": module_name,
                                    "target": target
                                }
                            })
                        # Gérer les imports directs (ex: from src.backend.agents.coder import CoderAgent)
                        for alias in node.names:
                            specific_target = f"{target}.{alias.name}"
                            if specific_target in modules:
                                edges.append({
                                    "data": {
                                        "source": module_name,
                                        "target": specific_target
                                    }
                                })
        except Exception:
            pass
            
    # Déduplication des edges
    unique_edges = []
    seen = set()
    for e in edges:
        sig = f"{e['data']['source']}->{e['data']['target']}"
        if sig not in seen:
            seen.add(sig)
            unique_edges.append(e)
            
    return {
        "nodes": nodes,
        "edges": unique_edges
    }
