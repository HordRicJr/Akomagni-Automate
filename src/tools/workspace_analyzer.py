import os
from pathlib import Path
from typing import Dict, Any, List

class WorkspaceAnalyzer:
    """
    Analyse statiquement le projet ouvert pour extraire son contexte
    (Langages, Frameworks, Tests, Architecture).
    """
    
    def __init__(self, workspace_path: str):
        self.workspace_path = Path(workspace_path)
        self.context: Dict[str, Any] = {
            "path": str(self.workspace_path),
            "languages": [],
            "frameworks": [],
            "build_tools": [],
            "testing_tools": [],
            "architecture": "Unknown",
            "git_detected": False,
            "confidence_score": 0
        }

    def analyze(self) -> Dict[str, Any]:
        if not self.workspace_path.exists():
            return self.context
            
        self._check_git()
        self._detect_languages()
        self._detect_frameworks()
        self._detect_build_tools()
        self._calculate_confidence()
        
        return self.context
        
    def _check_git(self):
        self.context["git_detected"] = (self.workspace_path / ".git").exists()
        
    def _detect_languages(self):
        langs = set()
        for root, dirs, files in os.walk(self.workspace_path):
            if '.git' in dirs: dirs.remove('.git')
            if 'node_modules' in dirs: dirs.remove('node_modules')
            if 'venv' in dirs: dirs.remove('venv')
            if '.dart_tool' in dirs: dirs.remove('.dart_tool')
            if '.venv' in dirs: dirs.remove('.venv')
            if '__pycache__' in dirs: dirs.remove('__pycache__')
            if 'build' in dirs: dirs.remove('build')
            
            for file in files:
                if file.endswith('.py'): langs.add('Python')
                elif file.endswith('.dart'): langs.add('Dart')
                elif file.endswith('.js') or file.endswith('.jsx'): langs.add('JavaScript')
                elif file.endswith('.ts') or file.endswith('.tsx'): langs.add('TypeScript')
                elif file.endswith('.java'): langs.add('Java')
                elif file.endswith('.go'): langs.add('Go')
                elif file.endswith('.rs'): langs.add('Rust')
                elif file.endswith('.cpp') or file.endswith('.h'): langs.add('C++')
                elif file.endswith('.html'): langs.add('HTML')
                elif file.endswith('.css'): langs.add('CSS')
        
        self.context["languages"] = list(langs)
        
    def _detect_frameworks(self):
        frameworks = set()
        testing = set()
        
        # Python
        req_path = self.workspace_path / "requirements.txt"
        if req_path.exists():
            try:
                content = req_path.read_text(encoding="utf-8")
                if "fastapi" in content.lower(): frameworks.add("FastAPI")
                if "django" in content.lower(): frameworks.add("Django")
                if "flask" in content.lower(): frameworks.add("Flask")
                if "pytest" in content.lower(): testing.add("PyTest")
                if "pyside6" in content.lower(): frameworks.add("PySide6")
            except Exception: pass
            
        # Node
        pkg_path = self.workspace_path / "package.json"
        if pkg_path.exists():
            import json
            try:
                with open(pkg_path, "r", encoding="utf-8") as f:
                    pkg = json.load(f)
                    deps = {**pkg.get("dependencies", {}), **pkg.get("devDependencies", {})}
                    if "react" in deps: frameworks.add("React")
                    if "next" in deps: frameworks.add("Next.js")
                    if "vue" in deps: frameworks.add("Vue.js")
                    if "jest" in deps: testing.add("Jest")
            except Exception: pass
            
        # Flutter
        pub_path = self.workspace_path / "pubspec.yaml"
        if pub_path.exists():
            frameworks.add("Flutter")
            try:
                content = pub_path.read_text(encoding="utf-8")
                if "flutter_riverpod" in content: frameworks.add("Riverpod")
                if "bloc" in content: frameworks.add("BLoC")
                if "provider" in content: frameworks.add("Provider")
                if "flutter_test" in content: testing.add("Flutter Test")
            except Exception: pass
            
        self.context["frameworks"] = list(frameworks)
        self.context["testing_tools"] = list(testing)
        
    def _detect_build_tools(self):
        tools = set()
        if (self.workspace_path / "pom.xml").exists(): tools.add("Maven")
        if (self.workspace_path / "build.gradle").exists(): tools.add("Gradle")
        if (self.workspace_path / "Cargo.toml").exists(): tools.add("Cargo")
        if (self.workspace_path / "package.json").exists(): tools.add("NPM/Yarn/PNPM")
        if (self.workspace_path / "Makefile").exists(): tools.add("Make")
        if (self.workspace_path / "CMakeLists.txt").exists(): tools.add("CMake")
        
        self.context["build_tools"] = list(tools)
        
    def _calculate_confidence(self):
        score = 0
        if self.context["languages"]: score += 20
        if self.context["frameworks"]: score += 40
        if self.context["build_tools"]: score += 20
        if self.context["git_detected"]: score += 10
        if self.context["testing_tools"]: score += 10
        
        # Si on n'a trouvé que des langages mais pas de framework, le score est faible
        if len(self.context["frameworks"]) == 0 and len(self.context["languages"]) > 0:
            score -= 10
            
        self.context["confidence_score"] = max(0, min(100, score))

