from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.api.routers import insights
from app.api import deps
from app.api.security import current_user
from app.db import Base
from app.main import app
from app.models.core import Organization, User, Workload
from app.models.market import CarbonIntensityRecord, SpotPriceHistory


NOW = datetime(2026, 10, 31, 12, 45)


@pytest.fixture
def report_db(monkeypatch):
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    db = Session(engine)
    org = Organization(name="Org")
    db.add(org)
    db.flush()
    owner = User(email="owner@example.com", password_hash="x", org_id=org.id)
    coworker = User(email="coworker@example.com", password_hash="x", org_id=org.id)
    db.add_all([owner, coworker])
    db.flush()
    monkeypatch.setattr(insights, "utcnow", lambda: NOW)
    yield db, owner, coworker
    db.close()
    engine.dispose()


def _workload(user, mode):
    return Workload(
        org_id=user.org_id,
        user_id=user.id,
        name=f"{mode} job",
        image="image",
        workload_type="Batch / ETL",
        mode=mode,
        duration_h=1,
        deadline=NOW + timedelta(hours=4),
        min_vcpu=1,
        min_memory_gb=1,
        min_gpus=0,
        created_at=NOW - timedelta(days=2),
    )


def test_report_mode_breakdown_uses_only_current_user_workloads(report_db):
    db, owner, coworker = report_db
    db.add_all([
        _workload(owner, "Cost"),
        _workload(owner, "Cost"),
        _workload(owner, "Carbon"),
        _workload(coworker, "Balanced"),
    ])
    db.commit()

    result = insights.report(6, db, owner)

    assert result["mode_breakdown"] == [
        {"mode": "Carbon", "count": 1},
        {"mode": "Cost", "count": 2},
    ]


def test_market_charts_return_hourly_real_data(report_db):
    db, owner, _ = report_db
    earlier = NOW - timedelta(minutes=30)
    later = NOW - timedelta(minutes=10)
    db.add_all([
        CarbonIntensityRecord(
            region="eu-north-1", intensity=150, source="test", observed_at=earlier
        ),
        CarbonIntensityRecord(
            region="eu-north-1", intensity=120, source="test", observed_at=later
        ),
        CarbonIntensityRecord(
            region="us-east-1", intensity=200, source="test", observed_at=later
        ),
        SpotPriceHistory(
            region="eu-north-1", availability_zone="eu-north-1a",
            instance_type="g5.xlarge", spot_price=0.1, observed_at=earlier,
        ),
        SpotPriceHistory(
            region="eu-north-1", availability_zone="eu-north-1b",
            instance_type="g5.xlarge", spot_price=0.3, observed_at=later,
        ),
        SpotPriceHistory(
            region="us-east-1", availability_zone="us-east-1a",
            instance_type="g5.xlarge", spot_price=0.5, observed_at=later,
        ),
        SpotPriceHistory(
            region="eu-north-1", availability_zone="eu-north-1a",
            instance_type="m5.large", spot_price=0.04, observed_at=later,
        ),
        SpotPriceHistory(
            region="eu-north-1", availability_zone="eu-north-1a",
            instance_type="c5.2xlarge", spot_price=0.08,
            observed_at=NOW - timedelta(hours=25),
        ),
    ])
    db.commit()

    app.dependency_overrides[deps.get_db] = lambda: db
    app.dependency_overrides[current_user] = lambda: owner
    try:
        client = TestClient(app)
        carbon_response = client.get("/reports/carbon-trend")
        instance_types_response = client.get("/reports/spot-prices/instance-types")
        spot_response = client.get("/reports/spot-prices")
        alternate_spot_response = client.get(
            "/reports/spot-prices", params={"instance_type": "m5.large"}
        )
    finally:
        app.dependency_overrides.clear()

    assert carbon_response.status_code == 200
    assert carbon_response.json() == [{
        "time": "2026-10-31T12:00:00",
        "eu-north-1": 120,
        "us-east-1": 200,
    }]
    assert instance_types_response.status_code == 200
    assert instance_types_response.json() == ["g5.xlarge", "m5.large"]
    assert spot_response.status_code == 200
    assert spot_response.json() == [{
        "time": "2026-10-31T12:00:00",
        "eu-north-1": 0.2,
        "us-east-1": 0.5,
    }]
    assert alternate_spot_response.status_code == 200
    assert alternate_spot_response.json() == [{
        "time": "2026-10-31T12:00:00",
        "eu-north-1": 0.04,
    }]


def test_dashboard_savings_use_recommendations_vs_on_demand_and_run_now(report_db):
    db, owner, coworker = report_db
    owner_workload = _workload(owner, "Cost")
    owner_workload.plan = {
        "on_demand_cost": 100,
        "run_now_carbon_kg": 20,
        "best": {"cost": 60, "carbon_kg": 12},
    }
    no_baseline = _workload(owner, "Balanced")
    no_baseline.plan = {
        "on_demand_cost": None,
        "run_now_carbon_kg": None,
        "best": {"cost": 20, "carbon_kg": 2},
    }
    coworker_workload = _workload(coworker, "Carbon")
    coworker_workload.plan = {
        "on_demand_cost": 200,
        "run_now_carbon_kg": 40,
        "best": {"cost": 100, "carbon_kg": 5},
    }
    db.add_all([owner_workload, no_baseline, coworker_workload])
    db.commit()

    result = insights.dashboard(db, owner)

    assert result["cost_saved"] == 40
    assert result["cost_saved_pct"] == 40
    assert result["carbon_avoided_kg"] == 8
    assert result["carbon_avoided_pct"] == 40
    assert result["mode_breakdown"] == [
        {"mode": "Balanced", "count": 1},
        {"mode": "Cost", "count": 1},
    ]
