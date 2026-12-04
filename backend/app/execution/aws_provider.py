"""Real AWS provider with assumed-role credentials and S3 execution markers."""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

import boto3
from botocore.exceptions import BotoCoreError, ClientError

from ..collectors.config import REGIONS
from .datatypes import CapacityError, InstanceInfo, LaunchRequest
from .provider import CloudProvider
from .userdata import build_user_data

log = logging.getLogger(__name__)
TAG_MANAGED, TAG_RUN, TAG_ATTEMPT = "greencloud:managed", "greencloud:run-id", "greencloud:attempt"
CAPACITY_CODES = {
    "InsufficientInstanceCapacity", "InsufficientCapacity", "SpotMaxPriceTooLow",
    "MaxSpotInstanceCountExceeded", "VcpuLimitExceeded", "InstanceLimitExceeded", "Unsupported",
}
NOT_FOUND = {"InvalidInstanceID.NotFound", "InvalidInstanceID.Malformed"}
LAUNCH_GRACE = timedelta(seconds=90)
AL2023_PARAM = "/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-x86_64"
END_RE = re.compile(r"\((\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) GMT\)")


class AwsConnectionError(Exception):
    """AWS setup or access is invalid."""


@dataclass
class AwsConfig:
    bucket: str
    instance_profile: str
    bucket_region: str = "us-east-1"
    role_arn: str = ""
    external_id: str = ""
    access_key_id: str = ""
    secret_access_key: str = ""
    session_token: str = ""
    profile: str = ""
    regions: list[str] = field(default_factory=lambda: list(REGIONS))
    ami_ssm_param: str = AL2023_PARAM
    gpu_ami_ssm_param: str = ""
    root_volume_gb: int = 30


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _naive(value: datetime) -> datetime:
    return value.astimezone(timezone.utc).replace(tzinfo=None) if value.tzinfo else value


def _split(handle: str) -> tuple[str, str]:
    region, instance_id = handle.split(":", 1)
    if not region or not instance_id.startswith("i-"):
        raise ValueError("Invalid AWS instance handle.")
    return region, instance_id


def _end_time(instance: dict | None):
    match = END_RE.search((instance or {}).get("StateTransitionReason", "") or "")
    return datetime.strptime(match.group(1), "%Y-%m-%d %H:%M:%S") if match else None


def classify(instance: dict | None, exit_code: int | None, exit_at: datetime | None = None) -> InstanceInfo:
    if exit_code is not None:
        return InstanceInfo("finished" if exit_code == 0 else "failed", exit_at or _end_time(instance))
    if instance is None:
        return InstanceInfo("missing")
    if instance["State"]["Name"] in ("pending", "running"):
        return InstanceInfo("running")
    reason = (instance.get("StateReason") or {}).get("Code", "") or ""
    if reason.startswith("Server.SpotInstance"):
        return InstanceInfo("interrupted", _end_time(instance))
    return InstanceInfo("terminated", _end_time(instance))


class AwsProvider(CloudProvider):
    def __init__(self, cfg: AwsConfig, clock=None, session=None):
        self.cfg, self.clock = cfg, clock or _utcnow
        self._base = session or self._base_session()
        self._assumed, self._expiry = None, datetime.min
        self._clients, self._ami_cache, self._recent = {}, {}, {}

    def _base_session(self):
        kwargs = {}
        if self.cfg.profile:
            kwargs["profile_name"] = self.cfg.profile
        if self.cfg.access_key_id and self.cfg.secret_access_key:
            kwargs.update(
                aws_access_key_id=self.cfg.access_key_id,
                aws_secret_access_key=self.cfg.secret_access_key,
                aws_session_token=self.cfg.session_token or None,
            )
        return boto3.Session(**kwargs)

    @property
    def now(self) -> datetime:
        return self.clock()

    def _session(self):
        if not self.cfg.role_arn:
            return self._base
        if self._assumed is None or self.now >= self._expiry - timedelta(minutes=5):
            args = {"RoleArn": self.cfg.role_arn, "RoleSessionName": "greencloud-ai", "DurationSeconds": 3600}
            if self.cfg.external_id:
                args["ExternalId"] = self.cfg.external_id
            try:
                credentials = self._base.client("sts").assume_role(**args)["Credentials"]
            except (ClientError, BotoCoreError) as error:
                raise AwsConnectionError("Could not assume the configured AWS role.") from error
            self._assumed = boto3.Session(
                aws_access_key_id=credentials["AccessKeyId"],
                aws_secret_access_key=credentials["SecretAccessKey"],
                aws_session_token=credentials["SessionToken"],
            )
            self._expiry, self._clients = _naive(credentials["Expiration"]), {}
        return self._assumed

    def _client(self, service: str, region: str):
        session = self._session()
        key = (service, region)
        if key not in self._clients:
            self._clients[key] = session.client(service, region_name=region)
        return self._clients[key]

    def _s3(self):
        return self._client("s3", self.cfg.bucket_region)

    def _ami(self, region: str, instance_type: str) -> str:
        gpu = instance_type.split(".")[0].startswith(("g", "p"))
        parameter = self.cfg.gpu_ami_ssm_param if gpu else self.cfg.ami_ssm_param
        if not parameter:
            raise CapacityError("No GPU image is configured.")
        if (region, parameter) not in self._ami_cache:
            try:
                self._ami_cache[(region, parameter)] = self._client("ssm", region).get_parameter(Name=parameter)["Parameter"]["Value"]
            except (ClientError, BotoCoreError) as error:
                raise AwsConnectionError("Could not look up the configured machine image.") from error
        return self._ami_cache[(region, parameter)]

    def launch(self, req: LaunchRequest) -> str:
        if req.image and any(char in req.image for char in ";|&`$()"):
            raise ValueError("The workload image contains unsupported characters.")
        client = self._client("ec2", req.region)
        tags = [
            {"Key": TAG_MANAGED, "Value": "true"},
            {"Key": TAG_RUN, "Value": str(req.run_id)},
            {"Key": TAG_ATTEMPT, "Value": str(req.attempt_number)},
            {"Key": "Name", "Value": f"greencloud-run{req.run_id}-a{req.attempt_number}"},
        ]
        params = {
            "ImageId": self._ami(req.region, req.instance_type),
            "InstanceType": req.instance_type,
            "MinCount": 1, "MaxCount": 1, "ClientToken": req.token[:64],
            "IamInstanceProfile": {"Name": self.cfg.instance_profile},
            "InstanceInitiatedShutdownBehavior": "terminate",
            "MetadataOptions": {"HttpTokens": "required", "HttpPutResponseHopLimit": 2, "HttpEndpoint": "enabled"},
            "TagSpecifications": [
                {"ResourceType": "instance", "Tags": tags},
                {"ResourceType": "volume", "Tags": tags[:3]},
            ],
            "UserData": build_user_data(
                run_id=req.run_id, attempt=req.attempt_number, bucket=self.cfg.bucket,
                bucket_region=self.cfg.bucket_region, image=req.image,
                start_progress=req.start_progress,
                gpu=req.instance_type.split(".")[0].startswith(("g", "p")),
            ),
        }
        if self.cfg.root_volume_gb:
            params["BlockDeviceMappings"] = [{"DeviceName": "/dev/xvda", "Ebs": {
                "VolumeSize": self.cfg.root_volume_gb, "VolumeType": "gp3", "DeleteOnTermination": True}}]
        if req.purchase == "Spot":
            params["InstanceMarketOptions"] = {"MarketType": "spot", "SpotOptions": {
                "SpotInstanceType": "one-time", "InstanceInterruptionBehavior": "terminate"}}
        try:
            instance_id = client.run_instances(**params)["Instances"][0]["InstanceId"]
        except ClientError as error:
            code = error.response["Error"]["Code"]
            if code in CAPACITY_CODES:
                raise CapacityError(f"Capacity unavailable for {req.instance_type} in {req.region}.") from error
            raise AwsConnectionError("AWS refused to launch the instance.") from error
        handle = f"{req.region}:{instance_id}"
        self._recent[handle] = self.now
        return handle

    def describe(self, handle: str) -> InstanceInfo:
        region, instance_id = _split(handle)
        instance = None
        try:
            reservations = self._client("ec2", region).describe_instances(InstanceIds=[instance_id])["Reservations"]
            instance = reservations[0]["Instances"][0] if reservations else None
        except ClientError as error:
            if error.response["Error"]["Code"] not in NOT_FOUND:
                raise AwsConnectionError("AWS could not describe the instance.") from error
            if self.now - self._recent.get(handle, datetime.min) < LAUNCH_GRACE:
                return InstanceInfo("running")
        exit_code, exit_at = self._exit_code(instance_id)
        return classify(instance, exit_code, exit_at)

    def terminate(self, handle: str) -> None:
        region, instance_id = _split(handle)
        try:
            self._client("ec2", region).terminate_instances(InstanceIds=[instance_id])
        except ClientError as error:
            if error.response["Error"]["Code"] not in NOT_FOUND:
                raise AwsConnectionError("AWS could not terminate the instance.") from error

    def stop(self, handle: str) -> None:
        region, instance_id = _split(handle)
        try:
            self._client("ec2", region).stop_instances(InstanceIds=[instance_id])
        except ClientError as error:
            if error.response["Error"]["Code"] not in NOT_FOUND:
                raise AwsConnectionError("AWS could not stop the instance.") from error

    def notice(self, handle: str) -> bool:
        return self._head(f"instances/{_split(handle)[1]}/notice") is not None

    def heartbeat(self, handle: str):
        return self._head(f"instances/{_split(handle)[1]}/heartbeat")

    def latest_checkpoint(self, run_id: int):
        try:
            body = self._s3().get_object(Bucket=self.cfg.bucket, Key=f"runs/{run_id}/progress.json")["Body"].read()
            return min(1.0, max(0.0, float(json.loads(body)["progress"])))
        except ClientError as error:
            if error.response["Error"]["Code"] in ("NoSuchKey", "404"):
                return None
            raise AwsConnectionError("AWS could not read the checkpoint.") from error
        except (ValueError, KeyError, TypeError):
            log.warning("Ignoring unreadable progress for run %s", run_id)
            return None

    def list_running(self):
        result = []
        for region in self.cfg.regions:
            try:
                pages = self._client("ec2", region).get_paginator("describe_instances").paginate(Filters=[
                    {"Name": f"tag:{TAG_MANAGED}", "Values": ["true"]},
                    {"Name": "instance-state-name", "Values": ["pending", "running"]},
                ])
                for page in pages:
                    for reservation in page["Reservations"]:
                        for instance in reservation["Instances"]:
                            tags = {tag["Key"]: tag["Value"] for tag in instance.get("Tags", [])}
                            if TAG_RUN in tags:
                                result.append((f"{region}:{instance['InstanceId']}", int(tags[TAG_RUN]), _naive(instance["LaunchTime"])))
            except (ClientError, BotoCoreError):
                log.exception("Could not list instances in %s", region)
        return result

    def _head(self, key: str):
        try:
            return _naive(self._s3().head_object(Bucket=self.cfg.bucket, Key=key)["LastModified"])
        except ClientError as error:
            if error.response["Error"]["Code"] in ("404", "NoSuchKey", "NotFound"):
                return None
            raise AwsConnectionError("AWS could not read execution markers.") from error

    def _exit_code(self, instance_id: str):
        try:
            obj = self._s3().get_object(Bucket=self.cfg.bucket, Key=f"instances/{instance_id}/exit_code")
            return int(obj["Body"].read().strip()), _naive(obj["LastModified"])
        except ClientError as error:
            if error.response["Error"]["Code"] in ("NoSuchKey", "404"):
                return None, None
            raise AwsConnectionError("AWS could not read the exit marker.") from error
        except ValueError:
            return None, None


def check_connection(cfg: AwsConfig, session=None) -> dict[str, str]:
    """Verify AWS access and prerequisites without making EC2 changes."""
    if not cfg.bucket:
        raise AwsConnectionError("AWS_BUCKET is not configured.")
    if not cfg.bucket_region:
        raise AwsConnectionError("AWS_BUCKET_REGION is not configured.")
    if not cfg.instance_profile:
        raise AwsConnectionError("AWS_INSTANCE_PROFILE is not configured.")
    provider = AwsProvider(cfg, session=session)
    try:
        identity = provider._session().client("sts").get_caller_identity()
        provider._s3().head_bucket(Bucket=cfg.bucket)
        profile = provider._client("iam", cfg.bucket_region).get_instance_profile(
            InstanceProfileName=cfg.instance_profile
        )["InstanceProfile"]
        if profile.get("InstanceProfileName") != cfg.instance_profile:
            raise AwsConnectionError(
                "AWS_INSTANCE_PROFILE resolved to an unexpected instance profile."
            )
        if cfg.gpu_ami_ssm_param:
            provider._client("ssm", cfg.bucket_region).get_parameter(
                Name=cfg.gpu_ami_ssm_param
            )
    except (ClientError, BotoCoreError) as error:
        raise AwsConnectionError(
            "AWS credentials, S3, IAM instance profile, or configured GPU AMI access failed."
        ) from error
    return {
        "account_id": identity.get("Account", ""),
        "principal": identity.get("Arn", ""),
        "bucket": cfg.bucket,
        "bucket_region": cfg.bucket_region,
        "instance_profile": cfg.instance_profile,
        "instance_profile_status": "verified",
        "gpu_ami_ssm_status": "verified" if cfg.gpu_ami_ssm_param else "skipped",
    }
