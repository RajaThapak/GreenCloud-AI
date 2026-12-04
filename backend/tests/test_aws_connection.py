from datetime import datetime, timezone

from app.execution.aws_provider import AwsConfig, check_connection
from app.execution.aws_provider import AwsProvider


class _Body:
    def read(self):
        return b""


class _Client:
    def __init__(self):
        self.calls = []

    def get_caller_identity(self):
        self.calls.append(("get_caller_identity", {}))
        return {"Account": "123456789012", "Arn": "arn:aws:iam::123456789012:role/test"}

    def head_bucket(self, **kwargs):
        self.calls.append(("head_bucket", kwargs))

    def assume_role(self, **kwargs):
        self.calls.append(("assume_role", kwargs))
        return {
            "Credentials": {
                "AccessKeyId": "temporary-access",
                "SecretAccessKey": "temporary-secret",
                "SessionToken": "temporary-token",
                "Expiration": datetime.now(timezone.utc),
            }
        }


class _Session:
    def __init__(self):
        self.sts = _Client()
        self.s3 = _Client()
        self.iam = _Client()
        self.ssm = _Client()

    def client(self, service, **kwargs):
        if service == "sts":
            return self.sts
        if service == "s3":
            return self.s3
        if service == "iam":
            return self.iam
        if service == "ssm":
            return self.ssm
        raise AssertionError(f"Unexpected AWS service: {service}")


def _profile_response(client):
    client.get_instance_profile = lambda **kwargs: {
        "InstanceProfile": {
            "InstanceProfileName": kwargs["InstanceProfileName"],
            "Roles": [{"RoleName": kwargs["InstanceProfileName"]}],
        }
    }


def test_connection_check_uses_only_sts_and_s3():
    session = _Session()
    _profile_response(session.iam)
    result = check_connection(
        AwsConfig(
            bucket="greencloud-test",
            instance_profile="greencloud-profile",
            bucket_region="us-east-1",
        ),
        session=session,
    )
    assert result["bucket"] == "greencloud-test"
    assert result["instance_profile_status"] == "verified"
    assert result["gpu_ami_ssm_status"] == "skipped"
    assert session.sts.calls == [("get_caller_identity", {})]
    assert session.s3.calls == [("head_bucket", {"Bucket": "greencloud-test"})]
    assert session.ssm.calls == []


def test_connection_check_reads_configured_gpu_parameter(monkeypatch):
    session = _Session()
    _profile_response(session.iam)
    session.ssm.get_parameter = lambda **kwargs: {"Parameter": {"Value": "ami-123"}}

    result = check_connection(
        AwsConfig(
            bucket="greencloud-test",
            instance_profile="greencloud-profile",
            bucket_region="us-east-1",
            gpu_ami_ssm_param="/greencloud/gpu-ami",
        ),
        session=session,
    )

    assert result["gpu_ami_ssm_status"] == "verified"


def test_provider_assumes_configured_role_with_external_id(monkeypatch):
    base = _Session()
    assumed = _Session()
    monkeypatch.setattr("app.execution.aws_provider.boto3.Session", lambda **kwargs: assumed)
    provider = AwsProvider(
        AwsConfig(
            bucket="greencloud-test",
            instance_profile="greencloud-profile",
            role_arn="arn:aws:iam::123456789012:role/GreenCloudAccess",
            external_id="external-test",
        ),
        session=base,
    )
    assert provider._session() is assumed
    name, args = base.sts.calls[0]
    assert name == "assume_role"
    assert args["RoleArn"].endswith(":role/GreenCloudAccess")
    assert args["ExternalId"] == "external-test"
