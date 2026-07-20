import os
from pathlib import Path
from PySide6.QtGui import QIcon, QColor
from PySide6.QtCore import QSize

# Thème sombre moderne (Inspiration Cursor / VS Code)
COLORS = {
    "bg_app": "#1E1E1E",            # Fond principal de l'éditeur
    "bg_sidebar": "#252526",        # Fond des panneaux latéraux
    "bg_panel": "#181818",          # Fond du terminal et panneaux bas
    "bg_card": "#2D2D2D",           # Fond des cartes (ex: planificateur)
    "bg_input": "#3C3C3C",          # Champs de saisie
    "bg_hover": "#2A2D2E",          # Hover état
    "border": "#333333",            # Séparateurs discrets
    "border_focus": "#007FD4",      # Bordure active (Bleu IDE)
    "text_primary": "#CCCCCC",      # Texte principal lisible
    "text_secondary": "#858585",    # Texte secondaire/désactivé
    "text_active": "#FFFFFF",       # Texte actif
    "accent_blue": "#007ACC",       # Couleur de marque IDE
    "accent_green": "#89D185",      # Succès
    "accent_orange": "#CE9178",     # Avertissements
    "accent_red": "#F48771",        # Erreurs
    "accent_purple": "#C586C0",     # Infos système
}

# Base de la feuille de style globale
STYLESHEET = f"""
    QMainWindow {{
        background-color: {COLORS['bg_app']};
    }}
    QWidget {{
        color: {COLORS['text_primary']};
        font-family: 'Segoe UI', 'Inter', 'Roboto', sans-serif;
        font-size: 13px;
    }}
    
    QSplitter::handle {{
        background-color: {COLORS['border']};
        width: 1px;
    }}
    QSplitter::handle:hover {{
        background-color: {COLORS['accent_blue']};
    }}
    
    QFrame#sidebar_left, QFrame#sidebar_right {{
        background-color: {COLORS['bg_sidebar']};
    }}
    
    QFrame#panel_bottom {{
        background-color: {COLORS['bg_panel']};
        border-top: 1px solid {COLORS['border']};
    }}

    QFrame.SidebarCard {{
        background-color: {COLORS['bg_card']};
        border: 1px solid {COLORS['border']};
        border-radius: 6px;
    }}
    
    QLabel.SectionTitle {{
        font-size: 11px;
        font-weight: bold;
        text-transform: uppercase;
        color: {COLORS['text_secondary']};
        padding: 4px 0px;
    }}

    QPushButton.IconButton {{
        background-color: transparent;
        border: none;
        border-radius: 4px;
        color: {COLORS['text_secondary']};
        padding: 4px;
    }}
    QPushButton.IconButton:hover {{
        background-color: {COLORS['bg_hover']};
        color: {COLORS['text_primary']};
    }}

    QPushButton.ActionBtn {{
        background-color: {COLORS['bg_input']};
        border: 1px solid {COLORS['border']};
        border-radius: 4px;
        color: {COLORS['text_primary']};
        padding: 6px 12px;
    }}
    QPushButton.ActionBtn:hover {{
        background-color: {COLORS['bg_hover']};
        border: 1px solid {COLORS['accent_blue']};
    }}
    
    QLineEdit, QTextEdit {{
        background-color: {COLORS['bg_input']};
        border: 1px solid {COLORS['border']};
        border-radius: 4px;
        color: {COLORS['text_primary']};
        padding: 6px;
    }}
    QLineEdit:focus, QTextEdit:focus {{
        border: 1px solid {COLORS['border_focus']};
    }}

    QProgressBar {{
        background-color: {COLORS['bg_input']};
        border: 1px solid {COLORS['border']};
        border-radius: 4px;
        text-align: center;
        color: {COLORS['text_primary']};
        font-size: 11px;
        max-height: 14px;
    }}
    QProgressBar::chunk {{
        background-color: {COLORS['accent_blue']};
        border-radius: 3px;
    }}
"""

# ---------------------------------------------------------------------------
# Gestion des icônes SVG locales (Lucide Icons)
# ---------------------------------------------------------------------------
_ICONS_DIR = Path(".akomagni") / "icons"

LUCIDE_SVGS = {
    "message-square": '<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="{color}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"></path></svg>',
    "folder": '<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="{color}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 20h16a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-7.93a2 2 0 0 1-1.66-.9l-.82-1.2A2 2 0 0 0 7.93 3H4a2 2 0 0 0-2 2v13c0 1.1.9 2 2 2Z"></path></svg>',
    "network": '<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="{color}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="16" y="16" width="6" height="6" rx="1"></rect><rect x="2" y="16" width="6" height="6" rx="1"></rect><rect x="9" y="2" width="6" height="6" rx="1"></rect><path d="M5 16v-3a1 1 0 0 1 1-1h12a1 1 0 0 1 1 1v3"></path><path d="M12 12V8"></path></svg>',
    "terminal": '<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="{color}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="4 17 10 11 4 5"></polyline><line x1="12" y1="19" x2="20" y2="19"></line></svg>',
    "play": '<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="{color}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polygon points="5 3 19 12 5 21 5 3"></polygon></svg>',
    "square": '<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="{color}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="18" height="18" rx="2" ry="2"></rect></svg>',
    "settings": '<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="{color}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="3"></circle><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 0 1 0 2.83 2 2 0 0 1-2.83 0l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-2 2 2 2 0 0 1-2-2v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 0 1-2.83 0 2 2 0 0 1 0-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1-2-2 2 2 0 0 1 2-2h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 0 1 0-2.83 2 2 0 0 1 2.83 0l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 2-2 2 2 0 0 1 2 2v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 0 1 2.83 0 2 2 0 0 1 0 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 2 2 2 2 0 0 1-2 2h-.09a1.65 1.65 0 0 0-1.51 1z"></path></svg>',
    "brain": '<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="{color}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M9.5 2A2.5 2.5 0 0 1 12 4.5v15a2.5 2.5 0 0 1-4.96.44 2.5 2.5 0 0 1-2.96-3.08 3 3 0 0 1-.34-5.58 2.5 2.5 0 0 1 1.32-4.24 2.5 2.5 0 0 1 1.98-3A2.5 2.5 0 0 1 9.5 2Z"></path><path d="M14.5 2A2.5 2.5 0 0 0 12 4.5v15a2.5 2.5 0 0 0 4.96.44 2.5 2.5 0 0 0 2.96-3.08 3 3 0 0 0 .34-5.58 2.5 2.5 0 0 0-1.32-4.24 2.5 2.5 0 0 0-1.98-3A2.5 2.5 0 0 0 14.5 2Z"></path></svg>',
    "code": '<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="{color}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="16 18 22 12 16 6"></polyline><polyline points="8 6 2 12 8 18"></polyline></svg>',
    "search": '<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="{color}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="11" cy="11" r="8"></circle><line x1="21" y1="21" x2="16.65" y2="16.65"></line></svg>',
    "send": '<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="{color}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><line x1="22" y1="2" x2="11" y2="13"></line><polygon points="22 2 15 22 11 13 2 9 22 2"></polygon></svg>',
    "bot": '<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="{color}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="11" width="18" height="10" rx="2"></rect><circle cx="12" cy="5" r="2"></circle><path d="M12 7v4"></path><line x1="8" y1="16" x2="8" y2="16"></line><line x1="16" y1="16" x2="16" y2="16"></line></svg>',
    "user": '<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="{color}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M20 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2"></path><circle cx="12" cy="7" r="4"></circle></svg>'
}

def get_icon(name: str, color: str = COLORS["text_secondary"]) -> QIcon:
    """Génère un QIcon à partir d'un SVG en mémoire (hors-ligne)."""
    if name not in LUCIDE_SVGS:
        return QIcon()
        
    _ICONS_DIR.mkdir(parents=True, exist_ok=True)
    svg_content = LUCIDE_SVGS[name].replace("{color}", color)
    
    # Nom unique basé sur la couleur
    safe_color = color.replace("#", "")
    icon_path = _ICONS_DIR / f"{name}_{safe_color}.svg"
    
    if not icon_path.exists() or icon_path.read_text(encoding="utf-8") != svg_content:
        icon_path.write_text(svg_content, encoding="utf-8")
        
    return QIcon(str(icon_path))
