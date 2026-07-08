"""Detect project language from file presence and content."""

import os
import json
import re


def detect_language(repo_path: str) -> dict:
    """
    Detect the primary programming language of a repository.

    Returns:
        {"language": str, "language_version": str | None, "package_manager": str | None}
    """
    result = {"language": "unknown", "language_version": None, "package_manager": None}

    # Python detection
    python_markers = ["requirements.txt", "pyproject.toml", "Pipfile", "setup.py", "setup.cfg"]
    for marker in python_markers:
        if os.path.isfile(os.path.join(repo_path, marker)):
            result["language"] = "python"
            result["package_manager"] = _python_package_manager(marker)
            result["language_version"] = _detect_python_version(repo_path)
            return result

    # Node.js detection
    if os.path.isfile(os.path.join(repo_path, "package.json")):
        result["language"] = "nodejs"
        result["package_manager"] = _detect_node_package_manager(repo_path)
        result["language_version"] = _detect_node_version(repo_path)
        return result

    # Go detection
    if os.path.isfile(os.path.join(repo_path, "go.mod")):
        result["language"] = "go"
        result["package_manager"] = "go modules"
        result["language_version"] = _detect_go_version(repo_path)
        return result

    return result


def _python_package_manager(marker: str) -> str:
    mapping = {
        "requirements.txt": "pip",
        "pyproject.toml": "pip",
        "Pipfile": "pipenv",
        "setup.py": "pip",
        "setup.cfg": "pip",
    }
    return mapping.get(marker, "pip")


def _detect_python_version(repo_path: str) -> str | None:
    # Check .python-version
    pv_path = os.path.join(repo_path, ".python-version")
    if os.path.isfile(pv_path):
        try:
            with open(pv_path, "r", encoding="utf-8") as f:
                return f.read().strip()
        except (OSError, UnicodeDecodeError):
            pass

    # Check pyproject.toml for requires-python
    pyproject = os.path.join(repo_path, "pyproject.toml")
    if os.path.isfile(pyproject):
        try:
            with open(pyproject, "r", encoding="utf-8") as f:
                content = f.read()
            match = re.search(r'requires-python\s*=\s*"([^"]+)"', content)
            if match:
                return match.group(1).strip(">=<~! ")
        except (OSError, UnicodeDecodeError):
            pass

    # Check runtime.txt (Heroku-style)
    runtime = os.path.join(repo_path, "runtime.txt")
    if os.path.isfile(runtime):
        try:
            with open(runtime, "r", encoding="utf-8") as f:
                content = f.read().strip()
            if content.startswith("python-"):
                return content.replace("python-", "")
        except (OSError, UnicodeDecodeError):
            pass

    return None


def _detect_node_package_manager(repo_path: str) -> str:
    if os.path.isfile(os.path.join(repo_path, "pnpm-lock.yaml")):
        return "pnpm"
    if os.path.isfile(os.path.join(repo_path, "yarn.lock")):
        return "yarn"
    return "npm"


def _detect_node_version(repo_path: str) -> str | None:
    # Check .nvmrc
    nvmrc = os.path.join(repo_path, ".nvmrc")
    if os.path.isfile(nvmrc):
        try:
            with open(nvmrc, "r", encoding="utf-8") as f:
                return f.read().strip()
        except (OSError, UnicodeDecodeError):
            pass

    # Check package.json engines.node
    pkg = os.path.join(repo_path, "package.json")
    if os.path.isfile(pkg):
        try:
            with open(pkg, "r", encoding="utf-8") as f:
                data = json.load(f)
            engines = data.get("engines", {})
            if "node" in engines:
                return engines["node"]
        except (OSError, json.JSONDecodeError):
            pass

    return None


def _detect_go_version(repo_path: str) -> str | None:
    go_mod = os.path.join(repo_path, "go.mod")
    if os.path.isfile(go_mod):
        try:
            with open(go_mod, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if line.startswith("go "):
                        return line.split()[1]
        except (OSError, UnicodeDecodeError):
            pass
    return None
