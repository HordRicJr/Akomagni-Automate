import sys, os
from PySide6.QtWidgets import QApplication
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWebEngineCore import QWebEnginePage
from PySide6.QtCore import QUrl

class Page(QWebEnginePage):
    def javaScriptConsoleMessage(self, level, msg, line, source):
        print(f"JS: {msg} ({source}:{line})")

app = QApplication(sys.argv)
v = QWebEngineView()
p = Page()
v.setPage(p)
v.setUrl(QUrl.fromLocalFile(os.path.abspath('src/ui/chat.html')))
v.show()

# Quit after 3 seconds
from PySide6.QtCore import QTimer
QTimer.singleShot(3000, app.quit)

sys.exit(app.exec())
