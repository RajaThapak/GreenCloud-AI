import asyncio
import logging
from collections.abc import Callable

from sqlalchemy import select

from ..config import settings
from ..db import SessionLocal
from ..execution.manager import utcnow
from ..models.core import Workload
from ..scheduler.models import SchedulerError, WorkloadSpec
from ..scheduler.service import plan_workload

from .carbon import collect_carbon
from .config import REGIONS
from .pricing import collect_pricing
from .spot import collect_spot

logger = logging.getLogger(__name__)

SPOT_INTERVAL_SECONDS = 300
CARBON_INTERVAL_SECONDS = 1800
PRICING_INTERVAL_SECONDS = 86400

Collector = Callable[[str], int]
CollectorSpec = tuple[str, Collector, int]


def configured_collectors() -> list[CollectorSpec]:
    if not settings.market_data_collection_enabled:
        return []

    collectors: list[CollectorSpec] = []
    if settings.aws_access_key_id and settings.aws_secret_access_key:
        collectors.extend([
            ("spot", collect_spot, SPOT_INTERVAL_SECONDS),
            ("pricing", collect_pricing, PRICING_INTERVAL_SECONDS),
        ])
    else:
        logger.warning(
            "AWS market-data collectors are disabled; configure "
            "AWS_ACCESS_KEY_ID and AWS_SECRET_ACCESS_KEY with read-only permissions."
        )

    if settings.ELECTRICITYMAPS_TOKEN:
        collectors.append(("carbon", collect_carbon, CARBON_INTERVAL_SECONDS))
    else:
        logger.warning(
            "Carbon market-data collection is disabled; configure ELECTRICITYMAPS_TOKEN."
        )

    return collectors


def _collect_regions(name: str, collector: Collector) -> tuple[int, list[str]]:
    records_added = 0
    failed_regions = []
    for region in REGIONS:
        try:
            records_added += collector(region)
        except Exception:
            failed_regions.append(region)
            logger.exception("Market-data collector %s failed for %s.", name, region)
    return records_added, failed_regions


async def _run_periodically(name: str, collector: Collector, interval_seconds: int) -> None:
    while True:
        records_added, failed_regions = await asyncio.to_thread(
            _collect_regions, name, collector
        )
        logger.info(
            "Market-data collector %s added %s records.",
            name,
            records_added,
        )
        if failed_regions:
            logger.warning(
                "Market-data collector %s failed for regions: %s.",
                name,
                ", ".join(failed_regions),
            )
        if name in {"pricing", "carbon"}:
            try:
                replanned = await asyncio.to_thread(replan_pending_workloads)
            except Exception:
                logger.exception(
                    "Could not update pending workload plans after %s market-data refresh.",
                    name,
                )
            else:
                logger.info(
                    "Market-data refresh updated %s pending workload plans.",
                    replanned,
                )
        await asyncio.sleep(interval_seconds)


def replan_pending_workloads() -> int:
    updated = 0
    with SessionLocal.begin() as session:
        workloads = session.scalars(
            select(Workload).where(
                Workload.run_id.is_(None),
                Workload.status.in_(("PENDING_APPROVAL", "Awaiting approval")),
            )
        )
        for workload in workloads:
            if (workload.plan or {}).get("on_demand_cost") is not None:
                continue
            spec = WorkloadSpec(
                name=workload.name,
                duration_h=workload.duration_h,
                deadline=workload.deadline,
                mode=workload.mode,
                min_vcpu=workload.min_vcpu,
                min_memory_gb=workload.min_memory_gb,
                min_gpus=workload.min_gpus,
                allowed_regions=workload.allowed_regions,
                checkpointing=workload.checkpointing,
                preferred_region=workload.preferred_region,
                max_execution_cost=workload.max_execution_cost,
            )
            try:
                result = plan_workload(session, spec, now=utcnow(), save=False)
            except SchedulerError as error:
                logger.info(
                    "Pending workload %s still has no complete market-data plan: %s",
                    workload.id,
                    error,
                )
                continue
            workload.plan = result.to_dict()
            updated += 1
    return updated


def start_market_collectors() -> list[asyncio.Task]:
    return [
        asyncio.create_task(
            _run_periodically(name, collector, interval),
            name=f"market-data-{name}",
        )
        for name, collector, interval in configured_collectors()
    ]
