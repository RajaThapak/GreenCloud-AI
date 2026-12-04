from collections.abc import Iterator

from sqlalchemy.orm import Session

from ..config import settings
from ..db import SessionLocal
from ..execution.aws_provider import AwsConfig, AwsProvider
from ..execution.fake import FakeCloud
from ..execution.manager import RunManager, utcnow
from ..execution.placement import OptimizerPlacements
from .errors import ApiError
from .helpers import org_settings


def get_db() -> Iterator[Session]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


_cloud: FakeCloud | None = None
_aws: dict[tuple[str, str], AwsProvider] = {}


def _aws_cloud(db: Session | None, org_id: int | None) -> AwsProvider:
    if not settings.aws_bucket or not settings.aws_instance_profile:
        raise ApiError(503, "AWS is not configured. Set AWS_BUCKET and AWS_INSTANCE_PROFILE in .env.", "aws_not_configured")
    role, external = settings.aws_role_arn, settings.aws_external_id
    if db is not None and org_id is not None:
        connected = org_settings(db, org_id)
        if connected.aws_connected and connected.aws_role_arn:
            role, external = connected.aws_role_arn, connected.aws_external_id
    if (role, external) not in _aws:
        _aws[(role, external)] = AwsProvider(AwsConfig(
            bucket=settings.aws_bucket,
            instance_profile=settings.aws_instance_profile,
            bucket_region=settings.aws_bucket_region,
            role_arn=role,
            external_id=external,
            access_key_id=settings.aws_access_key_id,
            secret_access_key=settings.aws_secret_access_key,
            session_token=settings.aws_session_token,
            profile=settings.aws_profile,
            gpu_ami_ssm_param=settings.aws_gpu_ami_ssm_param,
        ), clock=utcnow)
    return _aws[(role, external)]


def get_cloud(db: Session | None = None, org_id: int | None = None):
    global _cloud
    if settings.cloud_provider == "aws":
        return _aws_cloud(db, org_id)
    if settings.cloud_provider != "fake":
        raise ApiError(501, "CLOUD_PROVIDER must be 'fake' or 'aws'.", "not_implemented")
    if _cloud is None:
        _cloud = FakeCloud(utcnow())
    return _cloud


def fake_cloud() -> FakeCloud:
    if settings.cloud_provider != "fake":
        raise ApiError(404, "Development endpoints only exist when CLOUD_PROVIDER=fake.", "not_found")
    return get_cloud()


def make_manager(db: Session, cloud) -> RunManager:
    return RunManager(db, cloud, OptimizerPlacements(db), clock=lambda: cloud.now)
