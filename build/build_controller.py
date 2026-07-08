"""
Build Controller – background loop that manages build concurrency.

Responsibilities:
  1. Dequeue pending BuildTasks (Redis) when running < BUILD_MAX_CONCURRENT.
  2. Create a Kaniko K8s Job for each dequeued task.
  3. Poll running K8s Jobs every TICK_INTERVAL seconds.
  4. On Job completion: update BuildJob.status in DB so deploy_worker can proceed.
     - success      → BuildJob.status = "success"
     - failed       → BuildJob.status = "failed",  Deployment.status = "failed"
     - timeout      → BuildJob.status = "build_timeout", Deployment.status = "build_timeout"

Concurrency limit (BUILD_MAX_CONCURRENT = 2) is enforced by counting
BuildJob rows with status = "running" in the DB – safe across restarts.
"""
import asyncio
import logging
from datetime import datetime, timezone

from sqlalchemy import select, func as sqlfunc

from models.base import AsyncSessionLocal
from models.build_job import BuildJob
from models.deployment import Deployment
from services.build_queue_service import dequeue_build
from services.build_job_service import (
    build_job_name,
    ensure_build_namespace,
    create_build_job,
    get_job_status,
    get_job_logs,
    delete_job,
)
from config import get_settings

settings = get_settings()
logger = logging.getLogger(__name__)

TICK_INTERVAL = 10  # seconds


# ─── helpers ──────────────────────────────────────────────────────────────────

async def _running_count(db) -> int:
    result = await db.execute(
        select(sqlfunc.count()).select_from(BuildJob).where(BuildJob.status == "running")
    )
    return result.scalar_one()


# ─── job completion handler ───────────────────────────────────────────────────

async def _handle_finished(db, build_job: BuildJob, k8s_status: str) -> None:
    """
    Called when a K8s Job reaches a terminal state.
    Updates BuildJob and (on failure/timeout) Deployment.
    On success the deploy_worker handles further Deployment state.
    """
    logs = await get_job_logs(build_job.k8s_job_name)
    build_job.logs = logs[-50_000:] if logs else ""
    build_job.finished_at = datetime.now(timezone.utc)

    dep = await db.get(Deployment, build_job.deployment_id)

    if k8s_status == "success":
        build_job.status = "success"
        logger.info("Build succeeded: job=%s dep=%s", build_job.k8s_job_name, build_job.deployment_id)

    elif k8s_status == "timeout":
        build_job.status = "build_timeout"
        if dep:
            dep.status = "build_timeout"
            dep.logs = (dep.logs or "") + "\n[BUILD TIMEOUT] Job exceeded time limit."
        logger.warning(
            "Build timed out (%ds): job=%s dep=%s",
            settings.BUILD_TIMEOUT_SECONDS, build_job.k8s_job_name, build_job.deployment_id,
        )

    else:  # "failed" or unexpected
        build_job.status = "failed"
        if dep:
            dep.status = "failed"
            dep.logs = (dep.logs or "") + f"\n[BUILD FAILED]\n{(logs or '')[-3_000:]}"
        logger.error("Build failed: job=%s dep=%s", build_job.k8s_job_name, build_job.deployment_id)

    await db.commit()

    # Clean up the finished K8s Job (and its pod) right away so the build
    # namespace doesn't accumulate completed jobs, and a re-run can't collide
    # with a leftover job of the same name. Best-effort — TTL is the backstop.
    try:
        await delete_job(build_job.k8s_job_name)
    except Exception:
        logger.warning(
            "Failed to delete finished K8s Job %s", build_job.k8s_job_name, exc_info=True
        )


# ─── main tick ────────────────────────────────────────────────────────────────

async def _tick(db) -> None:
    from services.settings_service import effective_int

    # ── 1. Start new jobs up to the concurrency limit ────────────────────────
    max_concurrent = effective_int("BUILD_MAX_CONCURRENT", settings.BUILD_MAX_CONCURRENT)
    running = await _running_count(db)
    while running < max_concurrent:
        task = await dequeue_build()
        if task is None:
            break  # queue empty

        job_name = build_job_name(task.deployment_id)
        full_image = f"{settings.K3S_REGISTRY}/{task.image_name}:{task.image_tag}"

        build_job = BuildJob(
            deployment_id=task.deployment_id,
            project_id=task.project_id,
            k8s_job_name=job_name,
            image_name=full_image,
            status="running",
            started_at=datetime.now(timezone.utc),
        )
        db.add(build_job)

        dep = await db.get(Deployment, task.deployment_id)
        if dep:
            dep.status = "building"
        await db.commit()

        try:
            await create_build_job(
                job_name=job_name,
                repo_url=task.repo_url,
                branch=task.branch,
                full_image=full_image,
                service_path=task.service_path,
            )
            running += 1
            logger.info(
                "Started build job=%s dep=%s image=%s",
                job_name, task.deployment_id, full_image,
            )
        except Exception:
            logger.exception("Failed to create K8s Job %s", job_name)
            build_job.status = "failed"
            if dep:
                dep.status = "failed"
                dep.logs = (dep.logs or "") + "\n[BUILD ERROR] Could not create K8s build job."
            await db.commit()

    # ── 2. Check all running jobs for completion ──────────────────────────────
    result = await db.execute(
        select(BuildJob).where(BuildJob.status == "running")
    )
    for build_job in result.scalars().all():
        try:
            k8s_status = await get_job_status(build_job.k8s_job_name)
        except Exception:
            logger.exception("Failed to get status for K8s Job %s", build_job.k8s_job_name)
            continue

        if k8s_status in ("success", "failed", "timeout"):
            await _handle_finished(db, build_job, k8s_status)
        elif k8s_status == "not_found":
            # Job was deleted externally; treat as failure
            logger.warning("K8s Job %s not found – marking as failed", build_job.k8s_job_name)
            await _handle_finished(db, build_job, "failed")


# ─── entry point ──────────────────────────────────────────────────────────────

async def run_build_controller() -> None:
    """
    Runs indefinitely alongside the FastAPI process.
    Errors in individual ticks are logged and retried; CancelledError stops the loop.
    """
    logger.info(
        "Build controller started  max_concurrent=%d  timeout=%ds  namespace=%s",
        settings.BUILD_MAX_CONCURRENT,
        settings.BUILD_TIMEOUT_SECONDS,
        settings.BUILD_NAMESPACE,
    )

    try:
        await ensure_build_namespace()
    except Exception:
        logger.warning("Could not ensure build namespace (K8s may not be reachable yet)")

    while True:
        try:
            async with AsyncSessionLocal() as db:
                await _tick(db)
        except asyncio.CancelledError:
            logger.info("Build controller stopping")
            raise
        except Exception:
            logger.exception("Build controller tick error – will retry in %ds", TICK_INTERVAL)

        await asyncio.sleep(TICK_INTERVAL)
