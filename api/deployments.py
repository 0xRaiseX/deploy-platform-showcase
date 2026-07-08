from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from models.base import get_db
from models.deployment import Deployment
from models.project import Project
from models.ai_hint import AIHint
from models.user import User
from api.deps import get_current_user
from api.schemas import DeploymentResponse, AIHintResponse

router = APIRouter(prefix="/deployments", tags=["deployments"])


@router.get("/recent", response_model=list[DeploymentResponse])
async def list_recent_deployments(
    limit: int = 20,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    result = await db.execute(
        select(Deployment, Project.name)
        .join(Project, Project.id == Deployment.project_id)
        .where(Project.owner_id == current_user.id)
        .order_by(Deployment.created_at.desc())
        .limit(limit)
    )
    return [
        DeploymentResponse(
            id=dep.id,
            project_id=dep.project_id,
            commit_sha=dep.commit_sha,
            status=dep.status,
            pod_name=dep.pod_name,
            url=dep.url,
            created_at=dep.created_at,
            updated_at=dep.updated_at,
            project_name=project_name,
        )
        for dep, project_name in result.all()
    ]


@router.get("/recent/hints", response_model=list[AIHintResponse])
async def list_recent_hints(
    limit: int = 10,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    failed_ids_result = await db.execute(
        select(Deployment.id)
        .join(Project, Project.id == Deployment.project_id)
        .where(Project.owner_id == current_user.id, Deployment.status == "failed")
        .order_by(Deployment.created_at.desc())
        .limit(10)
    )
    dep_ids = [row[0] for row in failed_ids_result.all()]

    if not dep_ids:
        return []

    result = await db.execute(
        select(AIHint)
        .where(AIHint.deployment_id.in_(dep_ids))
        .order_by(AIHint.created_at.desc())
        .limit(limit)
    )
    return result.scalars().all()


@router.get("/{deployment_id}", response_model=DeploymentResponse)
async def get_deployment(
    deployment_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    dep = await db.get(Deployment, deployment_id)
    if not dep:
        raise HTTPException(status_code=404, detail="Deployment not found")

    project = await db.get(Project, dep.project_id)
    if not project or project.owner_id != current_user.id:
        raise HTTPException(status_code=404, detail="Deployment not found")

    return DeploymentResponse(
        id=dep.id,
        project_id=dep.project_id,
        commit_sha=dep.commit_sha,
        status=dep.status,
        logs=dep.logs,
        pod_name=dep.pod_name,
        url=dep.url,
        created_at=dep.created_at,
        updated_at=dep.updated_at,
        project_name=project.name,
    )


@router.get("/{deployment_id}/hints", response_model=list[AIHintResponse])
async def get_ai_hints(
    deployment_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    dep = await db.get(Deployment, deployment_id)
    if not dep:
        raise HTTPException(status_code=404, detail="Deployment not found")

    project = await db.get(Project, dep.project_id)
    if not project or project.owner_id != current_user.id:
        raise HTTPException(status_code=404, detail="Deployment not found")

    result = await db.execute(
        select(AIHint)
        .where(AIHint.deployment_id == deployment_id)
        .order_by(AIHint.created_at.desc())
    )
    return result.scalars().all()
