"""
Repository auto-detection orchestrator.

Pipeline (heuristics-first, AI as optional supplement):
  1.  detect_language()
  2.  detect_framework()
  3.  detect_entrypoint()
  4.  detect_resources()
  5.  detect_env_vars()
  6.  analyze_dockerfile()       – uses dockerfile-parse when available
  7.  detect_monorepo()          – docker-compose / multi-Dockerfile / /services/ convention
  8.  scan_security()            – regex-based hardcoded-secret detection
  9.  _generate_warnings()
  10. [optional] AI explanation  – only if OPENAI_API_KEY set; explains, never overwrites
"""

import asyncio
import logging
from datetime import datetime, timezone

from .language_detector import detect_language
from .framework_detector import detect_framework
from .entrypoint_detector import detect_entrypoint
from .resource_detector import detect_resources
from .env_detector import detect_env_vars
from .dockerfile_analyzer import analyze_dockerfile
from .monorepo_detector import detect_monorepo
from .security_scanner import scan_security

logger = logging.getLogger(__name__)


async def analyze_repository(repo_path: str) -> dict:
    """
    Analyze a cloned repository and produce a Project Manifest.
    File I/O runs in an executor to avoid blocking the event loop.
    """
    loop = asyncio.get_event_loop()
    manifest = await loop.run_in_executor(None, _build_manifest, repo_path)

    # Step 10: AI supplement – non-blocking, non-fatal, only if configured
    try:
        from config import get_settings
        settings = get_settings()
        if settings.OPENAI_API_KEY:
            ai_summary = await _ai_explain(manifest)
            if ai_summary:
                manifest["ai_explanation"] = ai_summary
    except Exception:
        logger.debug("AI explanation skipped", exc_info=True)

    return manifest


def _build_manifest(repo_path: str) -> dict:
    """Synchronous manifest builder – called in executor."""
    logger.info("Auto-detection started: %s", repo_path)

    # Steps 1–6: language / framework / entrypoint / resources / env / dockerfile
    lang_info = detect_language(repo_path)
    language = lang_info["language"]

    fw_info = detect_framework(repo_path, language)
    framework = fw_info["framework"]

    ep_info = detect_entrypoint(repo_path, language, framework)
    resources = detect_resources(repo_path, language)
    env_vars = detect_env_vars(repo_path)
    docker_info = analyze_dockerfile(repo_path)

    # Step 7: monorepo
    mono_info = detect_monorepo(repo_path)

    # Step 8: security scan
    security_warnings = scan_security(repo_path)

    # Step 9: structural warnings (also surfaces critical security findings)
    warnings = _generate_warnings(language, ep_info, resources, docker_info, security_warnings)

    manifest = {
        "language": language,
        "language_version": lang_info.get("language_version"),
        "framework": framework,
        "framework_version": fw_info.get("framework_version"),
        "entrypoint": ep_info.get("entrypoint"),
        "entrypoint_command": ep_info.get("entrypoint_command"),
        "package_manager": lang_info.get("package_manager"),
        "has_dockerfile": docker_info["has_dockerfile"],
        "has_docker_compose": docker_info["has_docker_compose"],
        "is_monorepo": mono_info["is_monorepo"],
        "services": mono_info["services"],
        "resources": resources,
        "env_vars_detected": env_vars,
        "warnings": warnings,
        "security_warnings": security_warnings,
        "detected_at": datetime.now(timezone.utc).isoformat(),
    }

    logger.info(
        "Auto-detection complete: monorepo=%s services=%d resources=%d "
        "warnings=%d security=%d",
        mono_info["is_monorepo"],
        len(mono_info["services"]),
        len(resources),
        len(warnings),
        len(security_warnings),
    )
    return manifest


def _generate_warnings(
    language: str,
    ep_info: dict,
    resources: list[dict],
    docker_info: dict,
    security_warnings: list[dict],
) -> list[dict]:
    warnings = []

    if language == "unknown":
        warnings.append({
            "code": "UNKNOWN_LANGUAGE",
            "message": "Не удалось определить язык проекта. Укажите его вручную.",
            "severity": "high",
        })

    if not ep_info.get("entrypoint"):
        warnings.append({
            "code": "NO_ENTRYPOINT",
            "message": "Не удалось определить точку запуска. Укажите файл вручную.",
            "severity": "high",
        })

    sqlite_resources = [r for r in resources if r["type"] == "sqlite"]
    if sqlite_resources:
        warnings.append({
            "code": "SQLITE_DETECTED",
            "message": (
                "Проект использует SQLite — локальную файловую БД. "
                "Данные будут потеряны при перезапуске контейнера. "
                "Доступна только на тарифе Free / Dev."
            ),
            "severity": "medium",
        })
        warnings.append({
            "code": "SQLITE_NO_SCALE",
            "message": "При SQLite масштабирование недоступно (максимум 1 реплика).",
            "severity": "medium",
        })

    if not docker_info["has_dockerfile"]:
        warnings.append({
            "code": "NO_DOCKERFILE",
            "message": "Dockerfile не найден. Система создаст его автоматически.",
            "severity": "low",
        })

    # Surface security issues as structural warnings
    critical_sec = [w for w in security_warnings if w["severity"] == "critical"]
    if critical_sec:
        warnings.append({
            "code": "SECRETS_IN_CODE",
            "message": (
                f"Обнаружено {len(critical_sec)} критических проблем безопасности "
                "(приватные ключи / токены в коде). Исправьте до деплоя."
            ),
            "severity": "high",
        })
    elif security_warnings:
        warnings.append({
            "code": "POTENTIAL_SECRETS",
            "message": (
                f"Обнаружено {len(security_warnings)} потенциальных секретов. "
                "Проверьте вкладку Security перед подтверждением архитектуры."
            ),
            "severity": "medium",
        })

    return warnings


async def _ai_explain(manifest: dict) -> str | None:
    """
    Ask the LLM to explain the detected architecture in 2–3 sentences.
    Does NOT modify or override any detected values.
    """
    try:
        from openai import AsyncOpenAI
        from config import get_settings
        settings = get_settings()

        client = AsyncOpenAI(api_key=settings.OPENAI_API_KEY)
        summary = (
            f"Language: {manifest.get('language')}, "
            f"Framework: {manifest.get('framework')}, "
            f"Monorepo: {manifest.get('is_monorepo')}, "
            f"Services: {[s['name'] for s in manifest.get('services', [])]}, "
            f"Resources: {[r['type'] for r in manifest.get('resources', [])]}, "
            f"Has Dockerfile: {manifest.get('has_dockerfile')}, "
            f"Warnings: {[w['code'] for w in manifest.get('warnings', [])]}, "
            f"Security issues: {len(manifest.get('security_warnings', []))}"
        )
        response = await client.chat.completions.create(
            model=settings.OPENAI_MODEL,
            messages=[
                {
                    "role": "system",
                    "content": (
                        "Ты помощник DevOps-платформы. "
                        "Тебе передаётся результат статического анализа репозитория. "
                        "Напиши 2–3 предложения: что это за проект, какие есть риски, "
                        "что стоит проверить перед деплоем. "
                        "Опирайся только на переданные данные — не выдумывай."
                    ),
                },
                {"role": "user", "content": summary},
            ],
            max_tokens=250,
            temperature=0.3,
        )
        return response.choices[0].message.content.strip()
    except Exception:
        logger.debug("AI explanation failed", exc_info=True)
        return None
