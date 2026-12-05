from datetime import timedelta

from fastapi import APIRouter, Depends, Header, Query, Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ...collectors.config import REGIONS
from ...execution import states as S
from ...execution.manager import utcnow
from ...models.core import User, Workload
from ...models.execution import ExecutionRun
from ...models.market import CarbonIntensityRecord, PricingSnapshot, SpotPriceHistory
from ...scheduler.catalog import CATALOG
from ...scheduler.estimator import run_carbon_kg
from ...scheduler.forecast import BaselineForecaster
from ...scheduler.market import load_market
from ...scheduler.models import SchedulerError
from ...scheduler.models import WorkloadSpec
from ...scheduler.presets import suggest
from ...scheduler.service import plan_workload
from ..audit import audit
from ..deps import get_cloud, get_db, make_manager
from ..errors import ApiError
from ..helpers import detail, org_settings, summary
from ..schemas_v2 import ApproveIn, RejectIn, ReplanIn, RequirementsIn, WorkloadDetail, WorkloadIn, WorkloadSummary
from ..security import current_user, require_admin

router = APIRouter(tags=["workloads"])


def _owned(db: Session, user: User, workload_id: int) -> Workload:
    workload = db.get(Workload, workload_id)
    if workload is None or workload.org_id != user.org_id or (
        user.role != "Admin" and workload.user_id != user.id
    ):
        raise ApiError(404, "We could not find that workload.", "not_found")
    return workload


def _in_org(db: Session, user: User, workload_id: int) -> Workload:
    workload = db.get(Workload, workload_id)
    if workload is None or workload.org_id != user.org_id:
        raise ApiError(404, "We could not find that workload.", "not_found")
    return workload


def _spec(workload: Workload, mode: str | None = None) -> WorkloadSpec:
    return WorkloadSpec(
        workload.name, workload.duration_h, workload.deadline, mode or workload.mode,
        workload.min_vcpu, workload.min_memory_gb, workload.min_gpus,
        workload.allowed_regions or None, workload.checkpointing,
        workload.preferred_region, workload.max_execution_cost,
    )


def _month_spend(db: Session, org_id: int) -> float:
    first = utcnow().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    query = (
        select(func.coalesce(func.sum(ExecutionRun.actual_cost), 0.0))
        .select_from(ExecutionRun)
        .join(Workload, Workload.run_id == ExecutionRun.id)
        .where(Workload.org_id == org_id, ExecutionRun.started_at >= first)
    )
    return float(db.scalar(query) or 0)


@router.post("/requirements/suggest")
def requirements(body: RequirementsIn, user: User = Depends(current_user)):
    result = suggest(body.workload_type, body.needs_gpu)
    return {"vcpu": result["vcpu"], "memory_gb": result["memory_gb"], "gpus": result["gpus"], "note": result["note"]}


@router.post("/workloads", response_model=WorkloadDetail, status_code=201)
def create_workload(
    body: WorkloadIn,
    response: Response,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key", max_length=100),
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    if idempotency_key:
        existing = db.scalar(select(Workload).where(
            Workload.user_id == user.id, Workload.idempotency_key == idempotency_key
        ))
        if existing:
            response.status_code = 200
            return detail(db, existing)

    if body.preferred_region and body.preferred_region not in REGIONS:
        raise ApiError(422, "Choose a supported preferred execution region.", "bad_region")
    org = org_settings(db, user.org_id)
    allowed = body.allowed_regions or org.regions or None
    if body.preferred_region and allowed and body.preferred_region not in allowed:
        raise ApiError(422, "The preferred region must be included in the eligible regions.", "bad_region")
    spec = WorkloadSpec(
        body.name, body.duration_h, body.deadline, body.mode, body.min_vcpu,
        body.min_memory_gb, body.min_gpus, allowed, body.checkpointing,
        body.preferred_region, body.max_execution_cost,
    )
    try:
        plan = plan_workload(db, spec, save=False).to_dict()
    except SchedulerError:
        plan = None
    workload = Workload(
        org_id=user.org_id, user_id=user.id, name=body.name, description=body.description,
        image=body.image, workload_type=body.workload_type, mode=body.mode, priority=body.priority,
        duration_h=body.duration_h,
        deadline=body.deadline, min_vcpu=body.min_vcpu, min_memory_gb=body.min_memory_gb,
        preferred_region=body.preferred_region,
        min_gpus=body.min_gpus, max_execution_cost=body.max_execution_cost,
        interruption_tolerance=body.interruption_tolerance,
        allowed_regions=allowed, checkpointing=body.checkpointing, status="PENDING_APPROVAL",
        plan=plan, idempotency_key=idempotency_key,
    )
    db.add(workload)
    db.flush()
    audit(db, user, "workload.create", workload.id, {"mode": workload.mode})
    db.commit()
    return detail(db, workload)


@router.get("/workloads", response_model=list[WorkloadSummary])
def list_workloads(
    status: str | None = None,
    search: str | None = Query(default=None, max_length=200),
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    query = select(Workload).where(Workload.org_id == user.org_id).order_by(Workload.id.desc())
    if user.role != "Admin":
        query = query.where(Workload.user_id == user.id)
    if search:
        query = query.where(Workload.name.ilike(f"%{search.strip()}%"))
    rows = [summary(db, row) for row in db.scalars(query)]
    return [row for row in rows if not status or row.status == status]


@router.get("/workloads/{workload_id}", response_model=WorkloadDetail)
def get_workload(workload_id: int, db: Session = Depends(get_db), user: User = Depends(current_user)):
    return detail(db, _owned(db, user, workload_id))


@router.get("/workloads/{workload_id}/comparison")
def workload_comparison(
    workload_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    workload = _owned(db, user, workload_id)
    now = utcnow()
    try:
        result = plan_workload(db, _spec(workload), now=now, save=False)
    except SchedulerError as error:
        return {
            "available": False,
            "unavailable_reason": str(error),
            "workload_id": workload.id,
            "on_demand": None,
            "recommended": None,
            "history": [],
        }

    best = result.best
    on_demand_carbon = None
    instance = CATALOG.get(best.instance)
    if instance is not None:
        market = load_market(db, now, workload.allowed_regions)
        forecaster = BaselineForecaster(market)
        on_demand_carbon = run_carbon_kg(
            forecaster, best.region, instance, now, workload.duration_h
        )

    since = now - timedelta(hours=24)
    history = {}
    price_rows = db.execute(
        select(PricingSnapshot.fetched_at, PricingSnapshot.price)
        .where(
            PricingSnapshot.region == best.region,
            PricingSnapshot.instance_type == best.instance,
            PricingSnapshot.fetched_at >= since,
            PricingSnapshot.fetched_at <= now,
        )
        .order_by(PricingSnapshot.fetched_at)
    )
    for observed_at, price in price_rows:
        history.setdefault(observed_at, {})["on_demand_hourly_usd"] = float(price)
    spot_rows = db.execute(
        select(SpotPriceHistory.observed_at, SpotPriceHistory.spot_price)
        .where(
            SpotPriceHistory.region == best.region,
            SpotPriceHistory.instance_type == best.instance,
            SpotPriceHistory.observed_at >= since,
            SpotPriceHistory.observed_at <= now,
        )
        .order_by(SpotPriceHistory.observed_at)
    )
    for observed_at, price in spot_rows:
        history.setdefault(observed_at, {})["spot_hourly_usd"] = float(price)
    carbon_rows = db.execute(
        select(CarbonIntensityRecord.observed_at, CarbonIntensityRecord.intensity)
        .where(
            CarbonIntensityRecord.region == best.region,
            CarbonIntensityRecord.observed_at >= since,
            CarbonIntensityRecord.observed_at <= now,
        )
        .order_by(CarbonIntensityRecord.observed_at)
    )
    for observed_at, intensity in carbon_rows:
        history.setdefault(observed_at, {})["carbon_g_per_kwh"] = float(intensity)

    on_demand_cost = result.on_demand_cost
    recommended_cost = best.cost
    return {
        "available": True,
        "unavailable_reason": None,
        "workload_id": workload.id,
        "duration_h": workload.duration_h,
        "on_demand": {
            "estimated_cost": on_demand_cost,
            "estimated_carbon_kg": on_demand_carbon,
            "region": best.region,
            "instance_type": best.instance,
            "purchase": "On-demand",
            "estimated_duration_h": workload.duration_h,
        },
        "recommended": {
            "estimated_cost": recommended_cost,
            "estimated_carbon_kg": best.carbon_kg,
            "potential_savings": (
                round(on_demand_cost - recommended_cost, 2)
                if on_demand_cost is not None else None
            ),
            "region": best.region,
            "instance_type": best.instance,
            "purchase": best.purchase,
            "estimated_duration_h": workload.duration_h,
            "interruption_risk": best.risk_label if best.purchase == "Spot" else None,
        },
        "within_maximum_cost": (
            workload.max_execution_cost is None
            or recommended_cost <= workload.max_execution_cost
        ),
        "history": [
            {"timestamp": observed_at.isoformat(), **values}
            for observed_at, values in sorted(history.items())
        ],
    }


@router.post("/workloads/{workload_id}/replan", response_model=WorkloadDetail)
def replan(workload_id: int, body: ReplanIn, db: Session = Depends(get_db), user: User = Depends(current_user)):
    workload = _owned(db, user, workload_id)
    if workload.run_id or workload.status not in {"Awaiting approval", "PENDING_APPROVAL"}:
        raise ApiError(409, "Only plans that are waiting for approval can be changed.", "not_editable")
    workload.plan = plan_workload(db, _spec(workload, body.mode), save=False).to_dict()
    workload.mode = body.mode
    audit(db, user, "workload.replan", workload.id, {"mode": body.mode})
    db.commit()
    return detail(db, workload)


@router.patch("/workloads/{workload_id}/approve", response_model=WorkloadDetail)
@router.post("/workloads/{workload_id}/approve", response_model=WorkloadDetail, include_in_schema=False)
def approve(
    workload_id: int,
    body: ApproveIn | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(require_admin),
):
    workload = _in_org(db, user, workload_id)
    if workload.run_id or workload.status not in {"Awaiting approval", "PENDING_APPROVAL"}:
        raise ApiError(409, "Only pending workloads can be approved.", "not_editable")
    plan = workload.plan or {}
    candidates = [plan.get("best"), *(plan.get("alternatives") or [])]
    candidate_index = body.candidate_index if body else 0
    if candidate_index >= len(candidates):
        raise ApiError(422, "That plan option is no longer available.", "invalid_candidate")
    selected = candidates[candidate_index]
    if selected is None and any(candidates):
        raise ApiError(422, "That plan option is no longer available.", "invalid_candidate")
    if selected is not None:
        workload.plan = {**plan, "best": selected}
    workload.status = "APPROVED"
    workload.approved_at = utcnow()
    workload.approved_by = user.id
    audit(db, user, "workload.approve", workload.id, {
        "candidate_index": candidate_index,
    })
    db.commit()
    return detail(db, workload)


@router.patch("/workloads/{workload_id}/reject", response_model=WorkloadDetail)
def reject_workload(
    workload_id: int,
    body: RejectIn,
    db: Session = Depends(get_db),
    user: User = Depends(require_admin),
):
    workload = _in_org(db, user, workload_id)
    if workload.run_id or workload.status not in {"Awaiting approval", "PENDING_APPROVAL"}:
        raise ApiError(409, "Only pending workloads can be rejected.", "not_editable")
    workload.status = "REJECTED"
    workload.rejected_at = utcnow()
    workload.rejected_by = user.id
    workload.rejection_reason = body.reason
    audit(db, user, "workload.reject", workload.id, {"reason": body.reason})
    db.commit()
    return detail(db, workload)


@router.post("/workloads/{workload_id}/cancel", response_model=WorkloadDetail)
def cancel(workload_id: int, db: Session = Depends(get_db), user: User = Depends(current_user)):
    workload = _owned(db, user, workload_id)
    run = db.get(ExecutionRun, workload.run_id) if workload.run_id else None
    if workload.status == "Cancelled" or (run and run.status in S.TERMINAL):
        raise ApiError(409, "This workload has already finished or been cancelled.", "not_editable")
    if run:
        make_manager(db, get_cloud(db, user.org_id)).cancel(run.id)
    else:
        workload.status = "Cancelled"
    audit(db, user, "workload.cancel", workload.id)
    db.commit()
    return detail(db, workload)
