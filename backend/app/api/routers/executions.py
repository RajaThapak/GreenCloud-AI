from __future__ import annotations

from fastapi import APIRouter, Depends, Path
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from ...execution import states as S
from ...execution.aws_provider import AwsConnectionError, AwsProvider
from ...execution.datatypes import CapacityError
from ...models.core import User, Workload
from ...models.execution import ExecutionRun, RunAttempt
from ..deps import get_cloud, get_db, make_manager
from ..errors import ApiError
from ..security import current_user

router = APIRouter(prefix="/executions", tags=["executions"])


def _owned_run(db: Session, user: User, run_id: int) -> ExecutionRun:
    query = (
        select(ExecutionRun)
        .outerjoin(Workload, Workload.run_id == ExecutionRun.id)
        .where(
            ExecutionRun.id == run_id,
            or_(
                ExecutionRun.user_id == user.id,
                (Workload.org_id == user.org_id)
                & ((Workload.user_id == user.id) | (user.role == "Admin")),
            ),
        )
    )
    run = db.scalar(query)
    if run is None:
        raise ApiError(404, "We could not find that execution.", "not_found")
    return run


def _active_attempt(db: Session, run_id: int) -> RunAttempt | None:
    return db.scalar(
        select(RunAttempt)
        .where(RunAttempt.run_id == run_id, RunAttempt.ended_at.is_(None))
        .order_by(RunAttempt.number.desc())
    )


def _run_response(db: Session, run: ExecutionRun, instance: dict | None = None) -> dict:
    attempt = _active_attempt(db, run.id)
    return {
        "run_id": run.id,
        "status": run.status,
        "progress": run.progress,
        "instance": instance,
        "attempt": (
            {
                "number": attempt.number,
                "instance_id": attempt.instance_id,
                "region": attempt.region,
                "instance_type": attempt.instance_type,
                "purchase": attempt.purchase,
            }
            if attempt
            else None
        ),
    }


def _provider_error(error: Exception) -> ApiError:
    if isinstance(error, AwsConnectionError):
        return ApiError(502, "The AWS operation could not be completed.", "aws_error")
    if isinstance(error, CapacityError):
        return ApiError(503, "EC2 capacity is currently unavailable.", "capacity_unavailable")
    if isinstance(error, PermissionError):
        return ApiError(502, "AWS denied the requested EC2 operation.", "provider_permission_denied")
    if isinstance(error, ValueError):
        return ApiError(404, str(error), "instance_not_found")
    if isinstance(error, NotImplementedError):
        return ApiError(503, "The configured cloud provider does not support this operation.", "provider_unavailable")
    return ApiError(502, "The EC2 operation could not be completed.", "provider_error")


@router.post("/{run_id}/launch")
def launch(
    run_id: int = Path(gt=0),
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    run = _owned_run(db, user, run_id)
    if run.status in S.TERMINAL:
        raise ApiError(409, f"This execution is already {run.status.lower()}.", "invalid_execution_state")
    if run.status == S.RUNNING:
        return _run_response(db, run)
    if run.status != S.SCHEDULED:
        raise ApiError(409, "Only approved scheduled executions can be launched.", "invalid_execution_state")
    try:
        run = make_manager(db, get_cloud(db, user.org_id)).start(run.id)
        db.commit()
    except (CapacityError, AwsConnectionError, PermissionError, ValueError, NotImplementedError) as error:
        db.rollback()
        raise _provider_error(error) from error
    return _run_response(db, run)


@router.get("/{run_id}/status")
def status(
    run_id: int = Path(gt=0),
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    run = _owned_run(db, user, run_id)
    attempt = _active_attempt(db, run.id)
    if attempt is None:
        return _run_response(db, run)
    try:
        cloud = get_cloud(db, user.org_id)
        if isinstance(cloud, AwsProvider):
            info = cloud.describe(attempt.instance_id)
            instance = {
                "instance_id": attempt.instance_id,
                "state": info.state,
                "region": attempt.region,
                "instance_type": attempt.instance_type,
            }
        else:
            instance = {
                "instance_id": attempt.instance_id,
                "state": cloud.describe(attempt.instance_id).state,
                "region": attempt.region,
                "instance_type": attempt.instance_type,
            }
    except (CapacityError, AwsConnectionError, PermissionError, ValueError, NotImplementedError, RuntimeError) as error:
        raise _provider_error(error) from error
    return _run_response(db, run, instance)


def _managed_attempt(
    db: Session, user: User, run_id: int, instance_id: str
) -> tuple[ExecutionRun, RunAttempt]:
    run = _owned_run(db, user, run_id)
    attempt = _active_attempt(db, run.id)
    if attempt is None or attempt.instance_id != instance_id:
        raise ApiError(404, "That instance is not active for this execution.", "instance_not_found")
    if run.status in S.TERMINAL:
        raise ApiError(409, f"This execution is already {run.status.lower()}.", "invalid_execution_state")
    return run, attempt


@router.post("/{run_id}/instances/{instance_id}/stop")
def stop(
    run_id: int = Path(gt=0),
    instance_id: str = Path(pattern=r"^(?:[A-Za-z0-9-]+:)?i-[A-Za-z0-9]+$"),
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    _, _ = _managed_attempt(db, user, run_id, instance_id)
    try:
        get_cloud(db, user.org_id).stop(instance_id)
        db.commit()
    except (AwsConnectionError, PermissionError, ValueError, NotImplementedError, RuntimeError) as error:
        db.rollback()
        raise _provider_error(error) from error
    return {"run_id": run_id, "instance_id": instance_id, "action": "stop", "status": "submitted"}


@router.post("/{run_id}/instances/{instance_id}/terminate")
def terminate(
    run_id: int = Path(gt=0),
    instance_id: str = Path(pattern=r"^(?:[A-Za-z0-9-]+:)?i-[A-Za-z0-9]+$"),
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    run, attempt = _managed_attempt(db, user, run_id, instance_id)
    try:
        manager = make_manager(db, get_cloud(db, user.org_id))
        manager.cancel(run.id)
        db.commit()
    except (AwsConnectionError, PermissionError, ValueError, NotImplementedError, RuntimeError) as error:
        db.rollback()
        raise _provider_error(error) from error
    return {
        "run_id": run.id,
        "instance_id": attempt.instance_id,
        "action": "terminate",
        "status": "submitted",
        "execution_status": run.status,
    }
