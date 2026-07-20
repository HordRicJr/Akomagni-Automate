"""
Interface graphique PySide6 — Application principale (Refonte Premium).
"""

from __future__ import annotations

import sys
import threading
import json
import html
from datetime import datetime

from loguru import logger
from PySide6.QtCore import Qt, QTimer, Signal, Slot, QSize, QObject
from PySide6.QtGui import QFont, QColor, QTextCursor, QIcon, QPalette
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QScrollArea,
    QProgressBar,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
    QWidget,
    QLineEdit,
    QCheckBox,
    QStyle,
    QComboBox
)

from src.core.config import settings
from src.ui.workers import (
    ProgressWebSocketWorker,
    TaskSubmitWorker,
    RAGIndexWorker,
    TaskActionWorker,
    create_worker_thread,
)
from src.ui.theme import COLORS, STYLESHEET, get_icon
from src.utils.paths import Paths

# ---------------------------------------------------------------------------
# Composant Chat Bubble et Communication Web
# ---------------------------------------------------------------------------

from PySide6.QtWebChannel import QWebChannel

class WebBackendAdapter(QObject):
    def __init__(self, parent=None):
        super().__init__(parent)
        
    @Slot(str, str)
    def applyCode(self, code: str, filename: str):
        if not filename:
            print("[UI] ⚡ Nom de fichier manquant. Impossible d'appliquer.")
            return
            
        print(f"\n[UI] ⚡ Demande d'application du code reçue pour : {filename}")
        try:
            from pathlib import Path
            import re

            # Utiliser workspace_target/ comme racine de l'espace de travail des agents
            # Le fichier cible est résolu à l'intérieur du bac à sable.
            safe_path = Paths.resolve_safe_path(Paths.workspace_target, filename)
            if safe_path is None:
                # Si le filename est absolu et valide (ex: venant d'un projet ouvert), l'accepter
                target_path = Path(filename)
            else:
                target_path = safe_path
            
            if not target_path.exists() and not target_path.parent.exists():
                target_path.parent.mkdir(parents=True, exist_ok=True)
                
            # Vérifier si c'est un block Diff
            if "<<<<" in code and "====" in code and ">>>>" in code:
                # Format Diff
                pattern = r"<<<<\n(.*?)\n?====\n(.*?)\n?>>>>"
                matches = re.findall(pattern, code, flags=re.DOTALL)
                
                if target_path.exists():
                    with open(target_path, "r", encoding="utf-8") as f:
                        content = f.read()
                        
                    backup_path = str(target_path) + ".bak"
                    with open(backup_path, "w", encoding="utf-8") as f:
                        f.write(content)
                        
                    for old_code, new_code in matches:
                        old_code_clean = old_code.replace("\r\n", "\n")
                        content_clean = content.replace("\r\n", "\n")
                        if old_code_clean in content_clean:
                            content = content_clean.replace(old_code_clean, new_code)
                        elif old_code_clean.strip() in content_clean:
                            content = content_clean.replace(old_code_clean.strip(), new_code.strip())
                            
                    with open(target_path, "w", encoding="utf-8") as f:
                        f.write(content)
                    print(f"[UI] ✅ Patch appliqué avec succès sur {filename} (Backup: .bak)")
            else:
                # Remplacement complet
                if target_path.exists():
                    with open(target_path, "r", encoding="utf-8") as f:
                        content = f.read()
                    backup_path = str(target_path) + ".bak"
                    with open(backup_path, "w", encoding="utf-8") as f:
                        f.write(content)
                        
                with open(target_path, "w", encoding="utf-8") as f:
                    f.write(code)
                print(f"[UI] ✅ Fichier {filename} remplacé/créé avec succès.")
                
        except Exception as e:
            print(f"[UI] ❌ Erreur lors de l'application : {e}")

    @Slot(str)
    def undoCode(self, filename: str):
        if not filename:
            return
            
        print(f"\n[UI] ↩️ Demande d'annulation (Undo) reçue pour : {filename}")
        try:
            from pathlib import Path
            target_path = Path(filename)
            backup_path = Path(str(target_path) + ".bak")
            
            if not backup_path.exists():
                print(f"[UI] ❌ Aucun fichier backup (.bak) trouvé pour {filename}.")
                return
                
            # Restore content
            with open(backup_path, "r", encoding="utf-8") as f:
                content = f.read()
            with open(target_path, "w", encoding="utf-8") as f:
                f.write(content)
                
            print(f"[UI] ✅ Undo réussi sur {filename}. Le fichier a été restauré à son état précédent.")
        except Exception as e:
            print(f"[UI] ❌ Erreur lors de l'annulation (Undo) : {e}")

    @Slot(str)
    def validatePlan(self, task_id: str):
        print(f"[UI] ⚡ Demande de validation du plan pour la tâche {task_id}")
        if self.parent():
            self.parent()._dispatch_action(task_id, "validate")

    @Slot(str)
    def approveReview(self, task_id: str):
        print(f"[UI] ⚡ Demande d'approbation du review pour la tâche {task_id}")
        if self.parent():
            self.parent()._dispatch_action(task_id, "approve")

    @Slot(str)
    def startCorrection(self, task_id: str):
        print(f"[UI] ⚡ L'utilisateur va entrer une correction pour {task_id}")
        if self.parent():
            self.parent()._prompt_input.setFocus()
            self.parent()._prompt_input.setPlaceholderText("Entrez vos instructions de correction...")

    @Slot(str)
    def redoTask(self, task_id: str):
        print(f"[UI] ⚡ Demande de redémarrage (Redo) pour la tâche {task_id}")
        if self.parent():
            self.parent()._dispatch_action(task_id, "redo")

    # Removed ChatBubble class


# ---------------------------------------------------------------------------
# Fenêtre principale
# ---------------------------------------------------------------------------

class MainWindow(QMainWindow):
    _status_signal = Signal(str, str)
    _system_bubble_signal = Signal(str, str)
    _step_signal = Signal(int) # 1 to 5

    def __init__(self) -> None:
        super().__init__()

        self.setWindowTitle("Akomagni Automate — Multi-Agent System (Premium Dark Mode)")
        self.setMinimumSize(1000, 700)
        self.resize(1200, 800)

        # État
        self._backend_thread = None
        self._ws_thread = None
        self._ws_worker = None
        self._submit_thread = None
        self._submit_worker = None
        self._current_task_id = ""

        self._current_task_id = ""

        self._current_msg_id: str = ""
        self._current_message_text: str = ""
        self._workspace_dir: str = ""

        self._status_signal.connect(self._do_status)
        self._system_bubble_signal.connect(self._do_system_bubble)
        self._step_signal.connect(self._update_steps)

        self._build_ui()

        QTimer.singleShot(500, self._start_backend)
        QTimer.singleShot(2000, self._start_websocket_listener)
        QTimer.singleShot(500, self._detect_workspace_context)

    def _detect_workspace_context(self) -> None:
        try:
            from src.tools.workspace_analyzer import WorkspaceAnalyzer
            from pathlib import Path
            analyzer = WorkspaceAnalyzer(str(Path.cwd()))
            ctx = analyzer.analyze()
            
            frameworks = ", ".join(ctx["frameworks"]) or "Aucun"
            langs = ", ".join(ctx["languages"][:3]) or "Aucun"
            score = ctx["confidence_score"]
            git_txt = "Oui" if ctx["git_detected"] else "Non"
            
            text = (
                f"<b>Projet détecté</b><br>"
                f"Frameworks: <span style='color:{COLORS['accent_blue']}'>{frameworks}</span><br>"
                f"Langages: {langs}<br>"
                f"Git: {git_txt} | Confiance: {score}%"
            )
            self._ws_context_label.setText(text)
        except Exception as e:
            self._ws_context_label.setText(f"Erreur d'analyse: {e}")

    def _build_ui(self) -> None:
        from PySide6.QtWidgets import QSplitter
        
        central = QWidget()
        self.setCentralWidget(central)
        main_layout = QVBoxLayout(central)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)
        
        # Main Splitter (Left Sidebar | Center | Right Sidebar)
        self.main_splitter = QSplitter(Qt.Orientation.Horizontal)
        main_layout.addWidget(self.main_splitter)
        
        # ==========================================
        # 1. PANNEAU GAUCHE (Navigation & Outils)
        # ==========================================
        sidebar_left = QFrame()
        sidebar_left.setObjectName("sidebar_left")
        sidebar_left.setMinimumWidth(250)
        sidebar_left_layout = QVBoxLayout(sidebar_left)
        sidebar_left_layout.setContentsMargins(16, 20, 16, 20)
        sidebar_left_layout.setSpacing(20)
        
        app_title = QLabel("Akomagni Automate")
        app_title.setStyleSheet(f"color: {COLORS['text_primary']}; font-size: 16px; font-weight: bold;")
        sidebar_left_layout.addWidget(app_title)
        
        # Card: Projet Cible (Workspace)
        ws_card = QFrame()
        ws_card.setProperty("class", "SidebarCard")
        ws_layout = QVBoxLayout(ws_card)
        
        lbl_ws = QLabel("PROJET CIBLE")
        lbl_ws.setProperty("class", "SectionTitle")
        ws_layout.addWidget(lbl_ws)
        
        self._workspace_btn = QPushButton("📂 Sélectionner un projet cible")
        self._workspace_btn.setProperty("class", "ActionBtn")
        self._workspace_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._workspace_btn.clicked.connect(self._on_select_workspace)
        ws_layout.addWidget(self._workspace_btn)
        
        self._workspace_lbl = QLabel("Aucun projet sélectionné")
        self._workspace_lbl.setStyleSheet(f"color: {COLORS['text_secondary']}; font-size: 11px;")
        self._workspace_lbl.setWordWrap(True)
        ws_layout.addWidget(self._workspace_lbl)
        
        sidebar_left_layout.addWidget(ws_card)
        
        # Card: Indexation (RAG)
        ctx_card = QFrame()
        ctx_card.setProperty("class", "SidebarCard")
        ctx_layout = QVBoxLayout(ctx_card)
        
        lbl_ctx = QLabel("BASE DE CONNAISSANCES")
        lbl_ctx.setProperty("class", "SectionTitle")
        ctx_layout.addWidget(lbl_ctx)
        
        self._rag_checkbox = QCheckBox("Mode Expert (RAG)")
        ctx_layout.addWidget(self._rag_checkbox)
        
        self._rag_path_input = QLineEdit()
        self._rag_path_input.setPlaceholderText("D:\\Connaissances...")
        ctx_layout.addWidget(self._rag_path_input)
        
        self._index_btn = QPushButton("Indexer")
        self._index_btn.setProperty("class", "ActionBtn")
        self._index_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._index_btn.clicked.connect(self._on_index_clicked)
        ctx_layout.addWidget(self._index_btn)
        
        sidebar_left_layout.addWidget(ctx_card)
        
        sidebar_left_layout.addStretch()
        
        # Boutons d'outils
        self._graph_btn = QPushButton("Graphe d'Architecture")
        self._graph_btn.setProperty("class", "ActionBtn")
        self._graph_btn.setIcon(get_icon("network", COLORS['accent_blue']))
        self._graph_btn.clicked.connect(self._on_graph_clicked)
        sidebar_left_layout.addWidget(self._graph_btn)
        
        self._term_btn = QPushButton("Terminal Intégré")
        self._term_btn.setProperty("class", "ActionBtn")
        self._term_btn.setIcon(get_icon("terminal", COLORS['accent_green']))
        self._term_btn.clicked.connect(self._on_term_clicked)
        sidebar_left_layout.addWidget(self._term_btn)
        
        self._stop_btn = QPushButton("Stopper")
        self._stop_btn.setObjectName("stop_all_btn")
        self._stop_btn.clicked.connect(self._on_stop_clicked)
        self._stop_btn.setEnabled(False)
        sidebar_left_layout.addWidget(self._stop_btn)
        
        self.main_splitter.addWidget(sidebar_left)

        # ==========================================
        # 2. ZONE CENTRALE (Chat & Terminal)
        # ==========================================
        center_splitter = QSplitter(Qt.Orientation.Vertical)
        
        # 2A. Chat Area
        chat_container = QWidget()
        chat_layout = QVBoxLayout(chat_container)
        chat_layout.setContentsMargins(0, 0, 0, 0)
        chat_layout.setSpacing(0)
        
        from PySide6.QtWebEngineWidgets import QWebEngineView
        from PySide6.QtCore import QUrl
        from pathlib import Path
        from PySide6.QtWebChannel import QWebChannel
        
        self.chat_view = QWebEngineView()
        self.chat_view.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)
        self.channel = QWebChannel()
        self.backend_adapter = WebBackendAdapter(self)
        self.channel.registerObject("backend", self.backend_adapter)
        self.chat_view.page().setWebChannel(self.channel)
        html_path = Path(__file__).parent / "chat.html"
        self.chat_view.page().setBackgroundColor(QColor("transparent"))
        self.chat_view.setUrl(QUrl.fromLocalFile(str(html_path)))
        
        chat_layout.addWidget(self.chat_view, stretch=1)
        
        # 2B. Input Area
        input_container = QFrame()
        input_container.setObjectName("panel_bottom")
        input_layout = QVBoxLayout(input_container)
        input_layout.setContentsMargins(20, 15, 20, 15)
        
        # Progress Bar & Status (Above input)
        header_layout = QHBoxLayout()
        self._progress_bar = QProgressBar()
        self._progress_bar.setRange(0, 100)
        self._progress_bar.setValue(0)
        self._progress_bar.setFormat("Prêt")
        header_layout.addWidget(self._progress_bar)
        self._lines_label = QLabel("Lignes: 0")
        self._lines_label.setStyleSheet(f"color: {COLORS['text_secondary']}; font-size: 11px;")
        header_layout.addWidget(self._lines_label)
        input_layout.addLayout(header_layout)
        
        # Input row
        input_row = QHBoxLayout()
        self._mode_combo = QComboBox()
        self._mode_combo.addItems(["Ask", "Edit", "Agent"])
        input_row.addWidget(self._mode_combo)
        
        self._prompt_input = QTextEdit()
        self._prompt_input.setPlaceholderText("Comment puis-je vous aider ?")
        self._prompt_input.setMaximumHeight(150)
        self._prompt_input.setMinimumHeight(40)
        input_row.addWidget(self._prompt_input, stretch=1)
        
        self._send_btn = QPushButton()
        self._send_btn.setIcon(get_icon("send", COLORS['accent_blue']))
        self._send_btn.setProperty("class", "IconButton")
        self._send_btn.setIconSize(QSize(20, 20))
        self._send_btn.clicked.connect(self._on_launch_clicked)
        input_row.addWidget(self._send_btn)
        
        input_layout.addLayout(input_row)
        chat_layout.addWidget(input_container)
        
        center_splitter.addWidget(chat_container)
        
        # 2C. Native Terminal Integration (Hidden by default)
        from src.ui.terminal import TerminalWidget
        self.term_window = TerminalWidget() # Actually we will use it as a widget, not window
        # We can re-parent it
        self.term_window.setParent(center_splitter)
        self.term_window.hide()
        center_splitter.addWidget(self.term_window)
        
        self.main_splitter.addWidget(center_splitter)

        # ==========================================
        # 3. PANNEAU DROIT (Contexte IA & Timeline)
        # ==========================================
        sidebar_right = QFrame()
        sidebar_right.setObjectName("sidebar_right")
        sidebar_right.setMinimumWidth(250)
        sidebar_right_layout = QVBoxLayout(sidebar_right)
        sidebar_right_layout.setContentsMargins(16, 20, 16, 20)
        sidebar_right_layout.setSpacing(15)
        
        # Contexte Projet
        ctx_info_card = QFrame()
        ctx_info_card.setProperty("class", "SidebarCard")
        ctx_info_layout = QVBoxLayout(ctx_info_card)
        
        lbl_info = QLabel("CONTEXTE INTELLIGENT")
        lbl_info.setProperty("class", "SectionTitle")
        ctx_info_layout.addWidget(lbl_info)
        
        self._ws_context_label = QLabel("Recherche...")
        self._ws_context_label.setWordWrap(True)
        ctx_info_layout.addWidget(self._ws_context_label)
        
        self._rag_status = QLabel("RAG: Désactivé")
        self._rag_status.setStyleSheet(f"color: {COLORS['text_secondary']};")
        ctx_info_layout.addWidget(self._rag_status)
        
        sidebar_right_layout.addWidget(ctx_info_card)
        
        from PySide6.QtWebEngineWidgets import QWebEngineView
        from PySide6.QtCore import QUrl
        from pathlib import Path
        
        self.ide_view = QWebEngineView()
        self.ide_view.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)
        html_path = Path(__file__).parent / "ide_panel.html"
        self.ide_view.page().setBackgroundColor(QColor("transparent"))
        self.ide_view.setUrl(QUrl.fromLocalFile(str(html_path)))
        
        sidebar_right_layout.addWidget(self.ide_view, stretch=1)
        sidebar_right_layout.addStretch()
        
        self._status_label = QLabel("Backend non démarré")
        sidebar_right_layout.addWidget(self._status_label)
        
        self.main_splitter.addWidget(sidebar_right)
        
        # Configuration des tailles initiales
        self.main_splitter.setSizes([250, 700, 250])

    # --- Actions ---

    @Slot()
    def _auto_resize_input(self) -> None:
        """Agrandit automatiquement la zone de saisie en fonction du texte."""
        doc_height = int(self._prompt_input.document().size().height())
        # Hauteur minimale de 60, max de 150
        new_height = max(60, min(doc_height + 20, 150))
        self._input_frame.setFixedHeight(new_height)
        if new_height == 150:
            self._prompt_input.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        else:
            self._prompt_input.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

    @Slot(int)
    def _update_steps(self, active_step: int) -> None:
        """Met à jour l'affichage des étapes dans la barre latérale. (Désactivé car la timeline est dynamique)"""
        pass

    @Slot()
    def _on_select_workspace(self):
        from PySide6.QtWidgets import QFileDialog
        # Par défaut, ouvrir dans workspace_target/ pour guider l'utilisateur vers le bac à sable
        default_dir = str(Paths.workspace_target)
        dir_path = QFileDialog.getExistingDirectory(
            self,
            "Sélectionner un dossier de travail (dans workspace_target/ de préférence)",
            default_dir,
        )
        if dir_path:
            self._workspace_dir = dir_path
            self._workspace_lbl.setText(dir_path)
            # Analyser le workspace sélectionné pour l'UI
            try:
                from src.tools.workspace_analyzer import WorkspaceAnalyzer
                analyzer = WorkspaceAnalyzer(dir_path)
                ctx = analyzer.analyze()
                frameworks = ", ".join(ctx["frameworks"]) or "Aucun"
                langs = ", ".join(ctx["languages"][:3]) or "Aucun"
                text = f"<b>{frameworks}</b> | {langs}"
                self._ws_context_label.setText(text)
            except Exception:
                pass

    def _on_launch_clicked(self) -> None:
        prompt = self._prompt_input.toPlainText().strip()
        if not prompt:
            self._system_bubble_signal.emit("Veuillez entrer une tâche.", COLORS["accent_orange"])
            return

        self._prompt_input.clear()
        self._send_btn.setEnabled(False)
        self._stop_btn.setEnabled(True)
        self._progress_bar.setValue(0)
        self._progress_bar.setFormat("Soumission de la tâche...")
        
        self._step_signal.emit(1)

        # User Bubble via JS
        import json
        import uuid
        msg_id = str(uuid.uuid4())
        safe_prompt = json.dumps(prompt)
        self.chat_view.page().runJavaScript(f"createMessage('{msg_id}', 'user', 'Vous', 'user'); updateMessage('{msg_id}', {safe_prompt});")
        
        self.backend_adapter._current_msg_id = None
        
        use_rag = self._rag_checkbox.isChecked()
        if use_rag:
            self._rag_status.setText(f"RAG: {self._rag_path_input.text() or 'Défaut'}")
        else:
            self._rag_status.setText("RAG: Désactivé")
            
        mode = self._mode_combo.currentText().replace("Mode: ", "").lower()
        workspace = getattr(self, "_workspace_dir", "")
        api_url = f"http://{settings.api_host}:{settings.api_port}"

        # Gérer la soumission vs envoi de message
        if self._current_task_id and mode == "agent":
            # On envoie un message à la tâche existante
            self._action_worker = TaskActionWorker(api_url, self._current_task_id, "message", {"message": prompt})
            self._action_thread, _ = create_worker_thread(self._action_worker)
            
            self._action_worker.finished.connect(lambda d: self._send_btn.setEnabled(True))
            self._action_worker.error.connect(self._on_task_submit_error)
            
            self._action_thread.finished.connect(self._action_thread.deleteLater)
            self._action_worker.finished.connect(self._action_thread.quit)
            self._action_worker.error.connect(self._action_thread.quit)
            
            self._action_thread.start()
        else:
            # Créer une nouvelle tâche
            self._submit_worker = TaskSubmitWorker(api_url, prompt, use_rag=use_rag, mode=mode, workspace_dir=workspace)
            self._submit_thread, _ = create_worker_thread(self._submit_worker)
    
            self._submit_worker.finished.connect(self._on_task_submitted)
            self._submit_worker.error.connect(self._on_task_submit_error)
    
            self._submit_thread.finished.connect(self._submit_thread.deleteLater)
            self._submit_worker.finished.connect(self._submit_thread.quit)
            self._submit_worker.error.connect(self._submit_thread.quit)
    
            self._submit_thread.start()

    def _dispatch_action(self, task_id: str, action: str):
        """Dispatche une action générique (validate, approve, redo) au backend."""
        api_url = f"http://{settings.api_host}:{settings.api_port}"
        self._action_worker = TaskActionWorker(api_url, task_id, action)
        self._action_thread, _ = create_worker_thread(self._action_worker)
        
        self._action_worker.finished.connect(lambda d: print(f"[UI] Action {action} réussie."))
        self._action_worker.error.connect(self._on_task_submit_error)
        
        self._action_thread.finished.connect(self._action_thread.deleteLater)
        self._action_worker.finished.connect(self._action_thread.quit)
        self._action_worker.error.connect(self._action_thread.quit)
        
        self._action_thread.start()

    @Slot()
    def _on_index_clicked(self) -> None:
        path = self._rag_path_input.text().strip()
        if not path:
            self._system_bubble_signal.emit("Veuillez spécifier un dossier à indexer.", COLORS["accent_orange"])
            return
            
        self._index_btn.setEnabled(False)
        self._index_btn.setText("[ Indexation... ]")
        self._system_bubble_signal.emit(f"Début de l'indexation de : {path}", COLORS["accent_blue"])
        
        api_url = f"http://{settings.api_host}:{settings.api_port}"
        # Si le chemin contient workspace_target ou est le workspace actuel, on indexe le projet
        from pathlib import Path
        workspace = getattr(self, "_workspace_dir", "")
        is_project = (workspace and Path(workspace).resolve() == Path(path).resolve()) or "workspace_target" in path
        endpoint = "/rag/index-project" if is_project else "/rag/index"
        
        self._index_worker = RAGIndexWorker(api_url, path, endpoint=endpoint)
        self._index_thread, _ = create_worker_thread(self._index_worker)
        
        self._index_worker.finished.connect(self._on_index_finished)
        self._index_worker.error.connect(self._on_index_error)
        
        self._index_thread.finished.connect(self._index_thread.deleteLater)
        self._index_worker.finished.connect(self._index_thread.quit)
        self._index_worker.error.connect(self._index_thread.quit)
        
        self._index_thread.start()

    @Slot(dict)
    def _on_index_finished(self, data: dict) -> None:
        count = data.get("files_indexed", 0)
        self._system_bubble_signal.emit(f"Indexation terminée ! {count} fichiers indexés.", COLORS["accent_green"])
        self._index_btn.setEnabled(True)
        self._index_btn.setText("[ Indexer ce dossier ]")

    @Slot(str)
    def _on_index_error(self, error_msg: str) -> None:
        self._system_bubble_signal.emit(f"Erreur d'indexation : {error_msg}", COLORS["accent_red"])
        self._index_btn.setEnabled(True)
        self._index_btn.setText("[ Indexer ce dossier ]")

    @Slot(dict)
    def _on_task_submitted(self, data: dict) -> None:
        task_id = data.get("task_id", "N/A")
        self._current_task_id = task_id
        self._status_signal.emit(f"Tâche {task_id} acceptée", COLORS["accent_green"])
        self._progress_bar.setFormat(f"Tâche {task_id} en cours...")
        self._progress_bar.setValue(5)
        
        # Reset timeline and IDE Panel
        self.ide_view.page().runJavaScript("resetPanel();")

    @Slot(str)
    def _on_task_submit_error(self, error_msg: str) -> None:
        self._system_bubble_signal.emit(f"Erreur : {html.escape(error_msg)}", COLORS["accent_red"])
        self._send_btn.setEnabled(True)
        self._progress_bar.setFormat("Erreur de soumission")

    @Slot()
    def _on_graph_clicked(self) -> None:
        """Affiche le graphe dans le panneau central à la place du chat ou en popup."""
        from PySide6.QtWebEngineWidgets import QWebEngineView
        from PySide6.QtCore import QUrl
        from pathlib import Path
        
        if not hasattr(self, "graph_window") or self.graph_window is None:
            self.graph_window = QMainWindow(self)
            self.graph_window.setWindowTitle("Akomagni Automate - Architecture")
            self.graph_window.resize(1000, 800)
            
            view = QWebEngineView()
            html_path = Path(__file__).parent / "graph.html"
            view.setUrl(QUrl.fromLocalFile(str(html_path)))
            
            self.graph_window.setCentralWidget(view)
        
        self.graph_window.show()

    @Slot()
    def _on_term_clicked(self) -> None:
        """Affiche ou masque le terminal natif intégré."""
        if hasattr(self, "term_window") and self.term_window is not None:
            if self.term_window.isHidden():
                self.term_window.show()
                # Ensure sizes are distributed evenly
                # The parent is center_splitter
                splitter = self.term_window.parentWidget()
                if splitter:
                    splitter.setSizes([700, 300])
            else:
                self.term_window.hide()

    @Slot()
    def _on_stop_clicked(self) -> None:
        self._system_bubble_signal.emit("Génération interrompue par l'utilisateur.", COLORS["accent_red"])
        self._stop_btn.setEnabled(False)
        self._send_btn.setEnabled(True)
        self._current_task_id = None
        if self._ws_worker:
            self._ws_worker.send_message('{"action": "stop_generation"}')

    @Slot(dict)
    def _on_progress_event(self, data: dict) -> None:
        action = data.get("action", "")
        if action == "stream_chunk":
            # On ignore complètement le stream du Planner pour ne pas l'afficher dans le chat
            if data.get("agent_name", "") == "Planification":
                return
                
            try:
                import json
                msg_data = json.loads(data.get("message", "{}"))
                token = msg_data.get("content", "")
            except:
                token = data.get("message", "")
                
            if not isinstance(token, str):
                import json
                token = json.dumps(token)
                
            self._current_message_text += token
            
            # Mise à jour du compteur de lignes
            line_count = self._current_message_text.count("\n")
            self._lines_label.setText(f"Lignes générées : {line_count}")
            
            if self._current_msg_id:
                import json
                safe_token = json.dumps(token)
                self.chat_view.page().runJavaScript(f"appendChunk('{self._current_msg_id}', {safe_token});")
            return

        agent_name = data.get("agent_name", "")
        message = data.get("message", "")
        progress = data.get("progress", 0.0)
        is_final = data.get("is_final", False)
        action = data.get("action", "")

        # Mise à jour des étapes
        if "Planification" in action or agent_name == "Planification":
            self._step_signal.emit(2)
            self._progress_bar.setFormat("Progression: Planification (Étape 2/5)")
        elif "Génération" in action or agent_name == "Codage":
            self._step_signal.emit(3)
            self._progress_bar.setFormat("Progression: Génération de Code (Étape 3/5)")
        elif "Revue" in action or agent_name == "Raisonnement":
            self._step_signal.emit(4)
            self._progress_bar.setFormat("Progression: Revue de Code (Étape 4/5)")

        if action in ["Planification de la tâche", "Génération du code", "Revue du code"]:
            if action == "Planification de la tâche":
                self._current_msg_id = None
                return
                
            icon = "system"
            role_lower = agent_name.lower()
            
            # Map role string to internal icon key
            if "plan" in role_lower:
                icon = "system"
            elif "user" in role_lower:
                icon = "user"
            elif "system" in role_lower:
                icon = "system"
            elif "reason" in role_lower:
                icon = "brain"
            elif "bot" in role_lower or "assistant" in role_lower or "agent" in role_lower:
                icon = "bot"

            import uuid
            self._current_msg_id = str(uuid.uuid4())
            self._current_message_text = ""
            self._lines_label.setText("Lignes générées : 0")
            
            self.chat_view.page().runJavaScript(f"createMessage('{self._current_msg_id}', 'agent', '{agent_name}', '{icon}');")
            return
            
        elif action in ["Fichiers créés"] or "Sauvegarde" in message:
            self._step_signal.emit(5)
            self._progress_bar.setFormat("Progression: Sauvegarde (Étape 5/5)")
            try:
                import json
                msg_data = json.loads(message)
                summary = msg_data.get("message", message)
            except:
                summary = message
            self._system_bubble_signal.emit(f"Sauvegarde réussie: {html.escape(summary)}", COLORS["accent_green"])
            
        elif "ÉCHEC" in action or "ERREUR" in message.upper():
            logger.error(f"Erreur Technique ou JSON: {message}")
            self._system_bubble_signal.emit("Une erreur interne est survenue lors du traitement. Reprise automatique...", COLORS["accent_orange"])
            for lbl in getattr(self, "_plan_checkboxes", []):
                if "⏳" in lbl.text() or "🔄" in lbl.text():
                    lbl.setText(lbl.text().replace("⏳", "❌").replace("🔄", "❌"))
                    lbl.setStyleSheet(f"color: {COLORS['accent_red']}; font-size: 11px;")
            
        if action == "Plan produit":
            self._system_bubble_signal.emit("Analyse de la demande terminée. Le plan d'exécution a été généré. Veuillez le valider.", COLORS["accent_blue"])
            
            # Send plan to IDE panel and Chat
            try:
                import json
                cleaned_message = message.replace('```json', '').replace('```', '').strip()
                plan_data = json.loads(cleaned_message)
                files = plan_data.get("arborescence", [])
                steps = plan_data.get("étapes", [])
                if not steps and "étapes_logiques" in plan_data:
                    steps = plan_data["étapes_logiques"]
                    
                safe_files = json.dumps(files)
                safe_steps = json.dumps(steps)
                safe_plan = json.dumps(plan_data)
                
                # Update Chat with Plan Card
                if hasattr(self, "_current_task_id"):
                    self.chat_view.page().runJavaScript(f"showPlanCard('{self._current_task_id}', {safe_plan});")
                
                # Update IDE Panel
                self.ide_view.page().runJavaScript(f"setPlan({safe_files}, {safe_steps});")
            except Exception as e:
                logger.error(f"Erreur parsing plan: {e}")
                
        elif action == "Génération du code":
            self.ide_view.page().runJavaScript("startBuild();")
            
        elif action == "Fichier généré" or "Fichiers créés" in action:
            self.ide_view.page().runJavaScript(f"updateBuildProgress('{agent_name}', {int(progress * 100)}, 'Fichier sauvegardé');")
            # Update Chat Notification
            if hasattr(self, "_current_task_id"):
                self.chat_view.page().runJavaScript(f"addFileNotification('{agent_name} generated', 'N/A');")
                
        elif action == "Revue générée" or agent_name == "Reviewer":
            try:
                import json
                cleaned_message = message.replace('```json', '').replace('```', '').strip()
                report_data = json.loads(cleaned_message)
                
                score = report_data.get("score", 0)
                metrics = report_data.get("metrics", {})
                safe_metrics = json.dumps(metrics)
                
                self.ide_view.page().runJavaScript(f"setReview({score}, {safe_metrics});")
                
                if hasattr(self, "_current_task_id"):
                    safe_report = json.dumps(report_data)
                    self.chat_view.page().runJavaScript(f"showReviewCard('{self._current_task_id}', {safe_report});")
            except Exception as e:
                logger.error(f"Erreur parsing review: {e}")

        # Update context
        if agent_name:
            import json
            try:
                # Refresh context with current agent
                current_text = self._ws_context_label.text()
                if "Agent Actif:" in current_text:
                    import re
                    new_ctx = re.sub(r"Agent Actif:.*?(<br>|$)", f"Agent Actif: <span style='color:{COLORS['accent_green']}'>{agent_name}</span><br>", current_text)
                    self._ws_context_label.setText(new_ctx)
                else:
                    self._ws_context_label.setText(current_text + f"<br><br>Agent Actif: <span style='color:{COLORS['accent_green']}'>{agent_name}</span>")
            except:
                pass
                
        if progress > 0:
            self._progress_bar.setValue(int(progress * 100))
            self._progress_bar.setFormat(f"{agent_name}: {action}")

        if is_final:
            if "ÉCHEC" in message:
                self._progress_bar.setFormat("Tâche échouée")
                self._progress_bar.setStyleSheet(f"QProgressBar::chunk {{ background-color: {COLORS['accent_red']}; border-radius: 3px; }}")
            else:
                self._progress_bar.setFormat("Tâche terminée !")
                self._progress_bar.setStyleSheet(f"QProgressBar::chunk {{ background-color: {COLORS['accent_green']}; border-radius: 3px; }}")
                self._step_signal.emit(6) # All done

            self._send_btn.setEnabled(True)
            self._stop_btn.setEnabled(False)

    @Slot(str, str)
    def _do_status(self, message: str, color: str) -> None:
        self._status_label.setText(f"● {message}")
        self._status_label.setStyleSheet(f"color: {color}; font-size: 11px;")
        
    @Slot(str, str)
    def _do_system_bubble(self, message: str, color: str) -> None:
        import json
        import uuid
        msg_id = str(uuid.uuid4())
        # Apply color inside HTML span
        safe_msg = json.dumps(f"<span style='color:{color}; font-weight:bold;'>{message}</span>")
        self.chat_view.page().runJavaScript(f"createMessage('{msg_id}', 'agent', 'Système', 'system'); updateMessage('{msg_id}', {safe_msg});")

    # --- Backend & WebSocket ---

    def _start_backend(self) -> None:
        self._status_signal.emit("Démarrage du backend FastAPI...", COLORS["accent_orange"])
        def _run_backend() -> None:
            try:
                import uvicorn
                uvicorn.run("src._legacy_backend.main:app", host=settings.api_host, port=settings.api_port, log_level="warning")
            except Exception as exc:
                logger.error(f"Erreur backend : {exc}")
        self._backend_thread = threading.Thread(target=_run_backend, daemon=True, name="backend-server")
        self._backend_thread.start()
        QTimer.singleShot(1500, self._check_backend_health)

    def _check_backend_health(self) -> None:
        try:
            import httpx
            with httpx.Client(timeout=3.0) as client:
                resp = client.get(f"http://{settings.api_host}:{settings.api_port}/health")
                if resp.status_code == 200:
                    self._status_signal.emit("Backend connecté", COLORS["accent_green"])
                    return
        except Exception:
            pass
        self._status_signal.emit("Backend en cours de démarrage...", COLORS["accent_orange"])
        QTimer.singleShot(2000, self._check_backend_health)

    def _start_websocket_listener(self) -> None:
        ws_url = f"ws://{settings.api_host}:{settings.api_port}/ws/progress"
        self._ws_worker = ProgressWebSocketWorker(ws_url)
        self._ws_thread, _ = create_worker_thread(self._ws_worker)
        self._ws_worker.progress_received.connect(self._on_progress_event)
        self._ws_worker.connected.connect(lambda: self._status_signal.emit("Backend connecté", COLORS["accent_green"]))
        self._ws_worker.disconnected.connect(lambda: self._status_signal.emit("Déconnecté. Reconnexion...", COLORS["accent_orange"]))
        self._ws_thread.start()

    def closeEvent(self, event: object) -> None:
        self._status_signal.emit("Arrêt de l'application...", COLORS["text_secondary"])
        if self._ws_worker:
            self._ws_worker.stop()
        if self._ws_thread and self._ws_thread.isRunning():
            self._ws_thread.quit()
            self._ws_thread.wait(3000)
        super().closeEvent(event)

def main() -> None:
    logger.remove()
    logger.add(sys.stderr, format="<green>{time:HH:mm:ss}</green> | <level>{level: <8}</level> | <cyan>{message}</cyan>", level="INFO")
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setStyleSheet(STYLESHEET)
    
    palette = QPalette()
    palette.setColor(QPalette.ColorRole.Window, QColor(COLORS["bg_app"]))
    palette.setColor(QPalette.ColorRole.WindowText, QColor(COLORS["text_primary"]))
    palette.setColor(QPalette.ColorRole.Base, QColor(COLORS["bg_app"]))
    palette.setColor(QPalette.ColorRole.AlternateBase, QColor(COLORS["bg_sidebar"]))
    palette.setColor(QPalette.ColorRole.Text, QColor(COLORS["text_primary"]))
    palette.setColor(QPalette.ColorRole.Button, QColor(COLORS["bg_sidebar"]))
    palette.setColor(QPalette.ColorRole.ButtonText, QColor(COLORS["text_primary"]))
    palette.setColor(QPalette.ColorRole.Highlight, QColor(COLORS["accent_blue"]))
    palette.setColor(QPalette.ColorRole.HighlightedText, QColor("#FFFFFF"))
    app.setPalette(palette)
    
    window = MainWindow()
    window.show()
    sys.exit(app.exec())

if __name__ == "__main__":
    main()

