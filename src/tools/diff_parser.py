import os
import re
from pathlib import Path
from loguru import logger

def extract_diff_blocks(text: str) -> list[tuple[str, str, str]]:
    """
    Extrait les blocs de diff du texte.
    Format attendu :
    ### filepath
    <<<<
    old code
    ====
    new code
    >>>>
    Retourne une liste de tuples (filepath, old_code, new_code).
    """
    pattern = r"###\s+([^\n]+)\n+<<<<\n(.*?)\n?====\n(.*?)\n?>>>>"
    matches = re.findall(pattern, text, flags=re.DOTALL)
    
    blocks = []
    for filepath, old_code, new_code in matches:
        blocks.append((filepath.strip(), old_code, new_code))
    return blocks

def apply_diffs(blocks: list[tuple[str, str, str]], workspace_dir: Path) -> dict[str, str]:
    """
    Applique les blocs de diff aux fichiers.
    Sauvegarde un fichier .bak avant modification.
    Retourne un résumé des actions effectuées.
    """
    stats = {}
    
    for filepath, old_code, new_code in blocks:
        full_path = workspace_dir / filepath
        
        if not full_path.exists():
            logger.error(f"Fichier introuvable pour le diff : {full_path}")
            stats[filepath] = "Échec (Fichier introuvable)"
            continue
            
        try:
            with open(full_path, "r", encoding="utf-8") as f:
                content = f.read()
                
            # Clean up line endings to prevent mismatch issues
            old_code_clean = old_code.replace("\r\n", "\n")
            content_clean = content.replace("\r\n", "\n")
            
            if old_code_clean not in content_clean:
                logger.warning(f"Le bloc à remplacer n'a pas été trouvé dans {filepath}")
                # Try a less strict search (ignoring leading/trailing whitespace)
                if old_code_clean.strip() in content_clean:
                    content_clean = content_clean.replace(old_code_clean.strip(), new_code.strip())
                else:
                    stats[filepath] = "Échec (Code original non trouvé)"
                    continue
            else:
                content_clean = content_clean.replace(old_code_clean, new_code)
                
            # Sauvegarde d'un backup
            backup_path = str(full_path) + ".bak"
            with open(backup_path, "w", encoding="utf-8") as f:
                f.write(content)
                
            # Écriture du nouveau contenu
            with open(full_path, "w", encoding="utf-8") as f:
                f.write(content_clean)
                
            stats[filepath] = "Modifié avec succès (Backup créé)"
            
        except Exception as exc:
            logger.error(f"Erreur d'application du diff sur {filepath}: {exc}")
            stats[filepath] = f"Échec ({exc})"
            
    return stats

