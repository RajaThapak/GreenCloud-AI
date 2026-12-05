from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.api import deps
from app.api.routers import workloads as workload_routes
from app.api.security import current_user
from app.collectors import runner as market_runner
from app.db import Base
from app.main import app
from app.models.core import Organization, User, Workload
from app.models.market import CarbonIntensityRecord, PricingSnapshot, SpotPriceHistory
from app.models.user import User as LegacyUser


def _candidate(region, instance, cost, carbon):
    start = datetime.now() + timedelta(minutes=5)
    finish = start + timedelta(hours=2)
    return {
        "region": region,
        "instance": instance,
        "purchase": "Spot",
        "start": start.isoformat(),
        "finish": finish.isoformat(),
        "cost": cost,
        "risk_adj_cost": cost,
        "carbon_kg": carbon,
        "risk_chance": 0.1,
        "risk_label": "Low",
        "score": 0,
    }


@pytest.fixture
def approval_setup(monkeypatch):
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine, tables=[LegacyUser.__table__])
    Base.metadata.create_all(engine)
    db = Session(engine)
    org = Organization(name="Test organization")
    db.add(org)
    db.flush()
    user = User(email="owner@example.com", password_hash="x", role="Admin", org_id=org.id)
    db.add(user)
    db.flush()

    recommended = _candidate("us-east-1", "c7i.large", 10, 4)
    alternative = _candidate("eu-north-1", "m7i.large", 12, 3)
    workload = Workload(
        org_id=org.id,
        user_id=user.id,
        name="test workload",
        image="example/image:latest",
        workload_type="Batch / ETL",
        mode="Balanced",
        duration_h=2,
        deadline=datetime.now() + timedelta(hours=4),
        min_vcpu=1,
        min_memory_gb=1,
        min_gpus=0,
        status="Awaiting approval",
        plan={
            "best": recommended,
            "alternatives": [alternative],
            "reasons": [],
            "warnings": [],
            "on_demand_cost": 20,
            "run_now_carbon_kg": 8,
            "relaxation_level": 0,
        },
    )
    db.add(workload)
    db.commit()

    def get_test_db():
        yield db

    app.dependency_overrides[deps.get_db] = get_test_db
    app.dependency_overrides[current_user] = lambda: user
    client = TestClient(app)

    yield client, db, workload, user, recommended, alternative

    app.dependency_overrides.clear()
    db.close()
    engine.dispose()


def test_approve_uses_selected_alternative_without_starting_execution(approval_setup):
    client, db, workload, user, _, alternative = approval_setup

    response = client.patch(
        f"/workloads/{workload.id}/approve",
        json={"candidate_index": 1},
    )

    assert response.status_code == 200, response.text
    result = response.json()
    assert result["plan"]["best"]["region"] == alternative["region"]
    assert result["status"] == "APPROVED"
    assert result["approved_by"] == user.id
    assert result["approved_at"] is not None
    assert workload.run_id is None


def test_market_refresh_replans_pending_workload_missing_price_baseline(
    approval_setup, monkeypatch
):
    _, db, workload, _, _, _ = approval_setup
    workload.plan = None
    db.commit()
    monkeypatch.setattr(
        market_runner,
        "SessionLocal",
        sessionmaker(bind=db.get_bind()),
    )
    expected_plan = {"on_demand_cost": 20, "best": {"cost": 10}}
    monkeypatch.setattr(
        market_runner,
        "plan_workload",
        lambda *_args, **_kwargs: SimpleNamespace(to_dict=lambda: expected_plan),
    )

    updated = market_runner.replan_pending_workloads()
    db.refresh(workload)

    assert updated == 1
    assert workload.plan == expected_plan
    assert db.scalar(select(Workload.id).where(Workload.run_id.is_not(None))) is None


def test_approve_without_candidate_keeps_recommended(approval_setup):
    client, _, workload, _, recommended, _ = approval_setup

    response = client.patch(f"/workloads/{workload.id}/approve")

    assert response.status_code == 200, response.text
    assert response.json()["plan"]["best"]["region"] == recommended["region"]


def test_approve_rejects_unknown_candidate_index(approval_setup):
    client, db, workload, _, _, _ = approval_setup

    response = client.patch(
        f"/workloads/{workload.id}/approve",
        json={"candidate_index": 2},
    )

    assert response.status_code == 422
    assert workload.status == "Awaiting approval"


def test_non_admin_cannot_approve_workload(approval_setup):
    client, db, workload, _, _, _ = approval_setup
    ordinary_user = User(
        email="user@example.com",
        password_hash="x",
        role="User",
        org_id=workload.org_id,
    )
    db.add(ordinary_user)
    db.commit()
    app.dependency_overrides[current_user] = lambda: ordinary_user

    response = client.patch(f"/workloads/{workload.id}/approve")

    assert response.status_code == 403
    assert workload.status == "Awaiting approval"


def test_rejection_persists_reason_without_execution(approval_setup):
    client, db, workload, user, _, _ = approval_setup

    response = client.patch(
        f"/workloads/{workload.id}/reject",
        json={"reason": "The requested window conflicts with maintenance."},
    )

    assert response.status_code == 200, response.text
    result = response.json()
    assert result["status"] == "REJECTED"
    assert result["rejected_by"] == user.id
    assert result["rejected_at"] is not None
    assert result["rejection_reason"] == "The requested window conflicts with maintenance."
    assert db.scalar(select(Workload.id).where(Workload.run_id.is_not(None))) is None


def test_submission_persists_pending_workload_and_is_idempotent(approval_setup):
    client, db, _, user, _, _ = approval_setup
    deadline = datetime.now() + timedelta(days=1)
    payload = {
        "name": "new ETL workload",
        "description": "Load nightly reporting tables.",
        "image": "example/etl:latest",
        "workload_type": "Batch / ETL",
        "priority": "High",
        "duration_h": 2,
        "deadline": deadline.isoformat(),
        "mode": "Cost",
        "min_vcpu": 2,
        "min_memory_gb": 4,
        "min_gpus": 0,
        "max_execution_cost": 50,
        "interruption_tolerance": "Low",
        "preferred_region": "us-east-1",
        "allowed_regions": ["us-east-1"],
    }
    headers = {"Idempotency-Key": "submission-test-key"}

    created = client.post("/workloads", json=payload, headers=headers)
    retried = client.post("/workloads", json=payload, headers=headers)

    assert created.status_code == 201, created.text
    assert retried.status_code == 200, retried.text
    assert retried.json()["id"] == created.json()["id"]
    assert created.json()["status"] == "PENDING_APPROVAL"
    saved = db.get(Workload, created.json()["id"])
    assert saved is not None
    assert saved.user_id == user.id
    assert saved.description == payload["description"]
    assert saved.priority == "High"
    assert saved.max_execution_cost == 50
    assert saved.preferred_region == "us-east-1"
    assert saved.created_at is not None
    assert any(row["id"] == saved.id for row in client.get("/workloads").json())
    assert client.get(f"/workloads/{saved.id}").json()["description"] == payload["description"]
    dashboard = client.get("/dashboard").json()
    assert dashboard["awaiting_approval"] == 2


def test_comparison_reports_unavailable_without_market_data(approval_setup):
    client, _, workload, _, _, _ = approval_setup

    response = client.get(f"/workloads/{workload.id}/comparison")

    assert response.status_code == 200
    assert response.json()["available"] is False
    assert response.json()["unavailable_reason"]
    assert response.json()["history"] == []


def test_comparison_uses_saved_market_records_for_compatible_instance(approval_setup, monkeypatch):
    client, db, workload, _, _, _ = approval_setup
    now = datetime.now()
    workload.allowed_regions = ["us-east-1"]
    db.add_all([
        PricingSnapshot(
            region="us-east-1", instance_type="t3.large", price=0.2, fetched_at=now
        ),
        SpotPriceHistory(
            region="us-east-1", availability_zone="us-east-1a",
            instance_type="t3.large", spot_price=0.08, observed_at=now,
        ),
        CarbonIntensityRecord(
            region="us-east-1", intensity=150, source="test", observed_at=now
        ),
    ])
    db.commit()
    best = SimpleNamespace(
        region="us-east-1",
        instance="t3.large",
        purchase="Spot",
        cost=8.5,
        carbon_kg=3.2,
        risk_label="Low",
    )
    monkeypatch.setattr(workload_routes, "utcnow", lambda: now)
    monkeypatch.setattr(
        workload_routes,
        "plan_workload",
        lambda *_args, **_kwargs: SimpleNamespace(best=best, on_demand_cost=20.0),
    )

    response = client.get(f"/workloads/{workload.id}/comparison")

    assert response.status_code == 200, response.text
    result = response.json()
    assert result["available"] is True
    assert result["on_demand"]["estimated_cost"] == 20
    assert result["on_demand"]["instance_type"] == result["recommended"]["instance_type"] == "t3.large"
    assert result["on_demand"]["estimated_carbon_kg"] is not None
    assert result["recommended"]["estimated_cost"] == 8.5
    assert result["recommended"]["estimated_carbon_kg"] == 3.2
    assert result["history"]


def test_invalid_workload_submission_is_rejected(approval_setup):
    client, db, _, _, _, _ = approval_setup

    response = client.post("/workloads", json={"name": "", "duration_h": -1})

    assert response.status_code == 422
    assert db.scalar(select(Workload.id).where(Workload.name == "")) is None


def test_rejection_requires_a_nonblank_reason(approval_setup):
    client, _, workload, _, _, _ = approval_setup

    response = client.patch(f"/workloads/{workload.id}/reject", json={"reason": "  "})

    assert response.status_code == 422
    assert workload.status == "Awaiting approval"
