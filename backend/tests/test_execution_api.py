from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.api.security import current_user
from app.db import Base
from app.execution.fake import FakeCloud
from app.execution.manager import RunManager
from app.models.core import Organization, User, Workload
from app.models.execution import ExecutionRun
from app.main import app
from app.api import deps
from app.api.routers import executions


NOW = datetime(2026, 10, 31, 0, 0)


class PlacementStub:
    def __call__(self, run, remaining_h, preference, now):
        return [
            SimpleNamespace(
                region="ap-south-1",
                instance="t3.micro",
                purchase="On-demand",
                price_per_h=0.01,
                kg_per_h=0.1,
            )
        ]


@pytest.fixture
def api():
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
    other_org = Organization(name="Other")
    db.add(other_org)
    db.flush()
    other = User(email="other@example.com", password_hash="x", org_id=other_org.id)
    db.add_all([owner, other])
    db.flush()
    run = ExecutionRun(
        workload_name="job",
        image="server-side-image",
        status="Scheduled",
        deadline=NOW + timedelta(hours=4),
        duration_h=1,
        checkpointing=True,
    )
    db.add(run)
    db.flush()
    workload = Workload(
        org_id=org.id,
        user_id=owner.id,
        name="job",
        image="server-side-image",
        workload_type="Batch / ETL",
        mode="Balanced",
        duration_h=1,
        deadline=run.deadline,
        min_vcpu=1,
        min_memory_gb=1,
        min_gpus=0,
        checkpointing=True,
        status="Scheduled",
        run_id=run.id,
    )
    db.add(workload)
    db.commit()
    cloud = FakeCloud(NOW)
    manager = RunManager(db, cloud, PlacementStub(), clock=lambda: cloud.now)

    def get_test_db():
        yield db

    app.dependency_overrides[deps.get_db] = get_test_db
    app.dependency_overrides[current_user] = lambda: owner
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(executions, "get_cloud", lambda *args: cloud)
    monkeypatch.setattr(executions, "make_manager", lambda session, provider: manager)
    client = TestClient(app)
    yield client, db, run, workload, owner, other, cloud
    monkeypatch.undo()
    app.dependency_overrides.clear()
    db.close()
    engine.dispose()


def test_execution_endpoints_require_authentication():
    assert TestClient(app).get("/executions/1/status").status_code == 401


def test_owner_can_launch_status_stop_and_terminate(api):
    client, db, run, workload, owner, _, cloud = api
    launched = client.post(f"/executions/{run.id}/launch")
    assert launched.status_code == 200
    instance_id = launched.json()["attempt"]["instance_id"]
    assert client.get(f"/executions/{run.id}/status").json()["instance"]["state"] == "running"
    assert client.post(f"/executions/{run.id}/instances/{instance_id}/stop").status_code == 200
    terminated = client.post(f"/executions/{run.id}/instances/{instance_id}/terminate")
    assert terminated.status_code == 200
    assert run.status == "Cancelled"
    assert cloud.describe(instance_id).state == "terminated"


def test_other_user_cannot_access_execution(api):
    client, db, run, workload, owner, other, cloud = api
    app.dependency_overrides[current_user] = lambda: other
    assert client.get(f"/executions/{run.id}/status").status_code == 404
    assert client.post(f"/executions/{run.id}/launch").status_code == 404


def test_invalid_state_and_instance_are_rejected(api):
    client, db, run, workload, owner, _, cloud = api
    run.status = "Completed"
    db.commit()
    assert client.post(f"/executions/{run.id}/launch").status_code == 409
    run.status = "Scheduled"
    db.commit()
    assert client.post(f"/executions/{run.id}/instances/not-an-instance/stop").status_code == 422
