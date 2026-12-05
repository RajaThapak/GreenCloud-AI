import asyncio
import logging
from collections.abc import Callable

from ..config import settings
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
        await asyncio.sleep(interval_seconds)


def start_market_collectors() -> list[asyncio.Task]:
    return [
        asyncio.create_task(
            _run_periodically(name, collector, interval),
            name=f"market-data-{name}",
        )
        for name, collector, interval in configured_collectors()
    ]
