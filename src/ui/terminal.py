import sys
import subprocess
from PySide6.QtWidgets import QWidget, QVBoxLayout, QTextEdit, QLineEdit
from PySide6.QtCore import Qt, Slot, Signal
from src.ui.app import COLORS

class TerminalWidget(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Terminal Intégré - Akomagni")
        self.resize(600, 400)
        
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        
        self.output_area = QTextEdit()
        self.output_area.setReadOnly(True)
        self.output_area.setStyleSheet(f"""
            background-color: {COLORS['bg_panel']};
            color: {COLORS['text_primary']};
            font-family: 'Consolas', monospace;
            font-size: 12px;
            border: 1px solid {COLORS['border']};
            border-radius: 4px;
            padding: 5px;
        """)
        
        self.input_line = QLineEdit()
        self.input_line.setPlaceholderText("Entrez une commande (ex: dir, python --version) et appuyez sur Entrée...")
        self.input_line.setStyleSheet(f"""
            background-color: {COLORS['bg_input']};
            color: {COLORS['text_primary']};
            font-family: 'Consolas', monospace;
            font-size: 12px;
            border: 1px solid {COLORS['border']};
            border-radius: 4px;
            padding: 8px;
        """)
        
        self.input_line.returnPressed.connect(self._execute_command)
        
        layout.addWidget(self.output_area)
        layout.addWidget(self.input_line)
        
        self.output_area.append("Akomagni Terminal (Windows/Natif) - Tapez 'clear' pour effacer.\n")

    @Slot()
    def _execute_command(self):
        cmd = self.input_line.text().strip()
        if not cmd:
            return
            
        self.input_line.clear()
        
        if cmd.lower() == "clear":
            self.output_area.clear()
            return
            
        self.output_area.append(f"<span style='color:{COLORS['accent_blue']}'>$ {cmd}</span>")
        
        try:
            # Execution synchrone pour la démo, on pourrait faire de l'async avec QProcess
            result = subprocess.run(
                cmd, 
                shell=True, 
                capture_output=True, 
                text=True, 
                cwd="."
            )
            
            if result.stdout:
                self.output_area.append(result.stdout)
            if result.stderr:
                self.output_area.append(f"<span style='color:{COLORS['accent_red']}'>{result.stderr}</span>")
                
        except Exception as e:
            self.output_area.append(f"<span style='color:{COLORS['accent_red']}'>Erreur : {str(e)}</span>")
            
        # Auto scroll to bottom
        scrollbar = self.output_area.verticalScrollBar()
        scrollbar.setValue(scrollbar.maximum())
