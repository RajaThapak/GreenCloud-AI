# GreenCloud AI: Chunk 8, Real AWS Integration

A step-by-step guide with copy-paste code. Chunk 8 replaces the simulated cloud with real AWS: the platform assumes a role in your AWS account, launches Spot or on-demand instances, runs your job in Docker, watches it, recovers it when it is interrupted, and cleans up after itself.

**Read this first: what is and is not verified**

- With a mock AWS (the `moto` library), the full test suite reports **93 passed**: the 66 tests from chunk 6, plus 27 for the AWS provider, the startup script, monitoring and the new wiring. Without `moto` installed, you get **80 passed, 1 skipped**.
- The CloudFormation template passes `cfn-lint`, and the startup script passes a `bash -n` syntax check. The demo job was run locally with a fake AWS command.
- **Nothing has been run against real AWS yet.** Mock AWS cannot prove that an IAM policy is exactly right, that a real Spot interruption looks as expected, or that a machine image boots as assumed. The smoke tests in Steps 7 and 8 exist for that. Expect that the first real run may need one or two small fixes, and the Troubleshooting section lists the likely ones.
- **Real money is involved.** A full test costs a few cents if you follow the steps, but only if you clean up. Do Step 1 (budget alert) before anything else, and Step 12 (cleanup) when you finish.

---

## Contents

1. How a run works on AWS
2. Before you start
3. Step 1: Protect your account
4. Step 2: Give the platform an identity
5. Step 3: Deploy the AWS setup template
6. Step 4: Add the code
7. Step 5: Tests
8. Step 6: Configure `.env`
9. Step 7: Smoke test, one instance and nothing else
10. Step 8: A full run through your API
11. Step 9: A job that checkpoints, and a real recovery
12. Step 10: Background monitoring
13. Step 11: Connecting a customer's AWS account
14. Step 12: Clean up
15. Troubleshooting
16. Limits, security notes and what comes next

---

## 1. How a run works on AWS

```
Your API (approve)
   |  1. assume the access role (temporary credentials, External ID checked)
   v
EC2 RunInstances  --- tagged greencloud:managed=true, with a startup script
   |
   v  2. the startup script installs Docker and runs YOUR image
Instance
   |-- every 30 s: writes  instances/<id>/heartbeat   to S3
   |-- on a Spot warning: writes  instances/<id>/notice, sends SIGTERM to your job
   |-- your job: writes  runs/<run id>/progress.json  (checkpoints, see the contract)
   '-- on exit: writes  instances/<id>/exit_code, then shuts the instance down

Run manager (every minute, or POST /admin/monitor)
   reads EC2 state + those S3 markers and decides:
      running | finished | failed | interrupted -> recover (chunk 5 policy) | terminated
```

Why S3 markers instead of talking to the instance directly? The instance has no public address and no open ports. It only needs to reach S3, which keeps it simple and safe.

**Handles.** The provider returns instance handles like `eu-north-1:i-0abc123`. The region is part of the handle, so every later call knows which region to ask.

**Where the pieces live**

| Piece | File |
| --- | --- |
| Talks to AWS (launch, describe, terminate, S3 markers) | `app/execution/aws_provider.py` |
| The startup script each instance runs | `app/execution/userdata.py` |
| Checks all active runs, removes orphans | `app/execution/monitor.py`, `app/execution/tasks.py` |
| Picks the simulated or real cloud | `app/api/deps.py` |
| One-click AWS setup (roles and bucket) | `infra/greencloud-account-setup.yaml` |
| One-instance safety test | `app/execution/aws_smoke.py` |
| A test job that checkpoints | `demo_job/` |

---

## 2. Before you start

- Chunks 1 to 7 are done and `pytest` passes.
- An AWS account you are happy to experiment in (not a production account).
- The IAM user from the collectors setup (`greencloud-collector`), and `aws configure` working: `aws sts get-caller-identity` prints it.
- A way to run admin-level AWS commands once: the AWS console, or **AWS CloudShell** (the `>_` icon in the console's top bar), which is already signed in.
- Docker Desktop on your computer (only for Step 9, building the demo job).
- Pick **one region** for your first tests, for example `us-east-1` or `eu-north-1`. Keep everything in it until it works.

---

## 3. Step 1: Protect your account

Do these before anything that can create billable resources.

1. **Budget alert.** Billing, then Budgets, then Create budget. Choose a monthly cost budget of about $5 with an email alert at 80%.
2. **Spot service-linked role** (a one-time AWS requirement for using Spot). In CloudShell or with admin credentials:


```powershell
aws iam create-service-linked-role --aws-service-name spot.amazonaws.com
```

It prints an error saying the role already exists if you or AWS created it earlier. That is fine.

3. **Check the default network exists in your chosen region.** The platform launches into the default network of the region:


```powershell
aws ec2 describe-vpcs --filters Name=isDefault,Values=true --region us-east-1 --query "Vpcs[].VpcId"
```

You should see one VPC id. If the list is empty, create one with `aws ec2 create-default-vpc --region us-east-1`.

4. **Check your Spot quota.** In the console open Service Quotas, then Amazon EC2, and look for the Spot instance request quota for standard instances in your region. New accounts usually have a small but sufficient quota for a `t3.large` (2 vCPUs). **GPU instances often start at a quota of 0**, and a quota request can take days, so this guide tests with CPU instances first.

**Check:** you have a budget alert, `describe-vpcs` shows a VPC, and the Spot role exists.

---

## 4. Step 2: Give the platform an identity

**What and why.** The platform never uses your admin credentials to launch instances. Instead it uses the IAM user from chunk 2, which is only allowed to do one extra thing: *assume* the narrow `GreenCloudAccess` role (created in Step 3). The role is what is allowed to launch and stop instances, and only instances the platform tagged itself.

First get your account ID:


```powershell
aws sts get-caller-identity --query Account --output text
```

Then, in the console, open IAM, then Users, then `greencloud-collector`, then Add permissions, then Create inline policy, then JSON, and paste this (replace `123456789012` with your account ID). Name it `assume-greencloud`:


```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Action": "sts:AssumeRole",
      "Resource": "arn:aws:iam::123456789012:role/GreenCloudAccess"
    }
  ]
}
```

Pick an External ID. It is a shared secret that stops anyone else from tricking the platform into using your role. Generate one:


```powershell
python -c "import secrets; print('gc-ext-' + secrets.token_hex(8))"
```

Keep that value. You need it in Steps 3 and 6.

**Check:** the policy appears under the user's permissions.

---

## 5. Step 3: Deploy the AWS setup template

**What and why.** This one template creates everything the platform needs in your account:

| Resource | Purpose |
| --- | --- |
| Checkpoint bucket | Holds job progress, heartbeats and exit codes. Private, encrypted, and files expire after 30 days |
| Instance role and profile | What the *instance* can do: read and write that bucket and pull images. Nothing else |
| `GreenCloudAccess` role | What the *platform* assumes. It can launch only instances tagged `greencloud:managed`, stop only such instances, pass only the instance role to EC2, and use only the bucket. It can trust only the platform account, and only with your External ID |

Create the file **`infra/greencloud-account-setup.yaml`** in your project:


**`infra/greencloud-account-setup.yaml`**

```yaml
AWSTemplateFormatVersion: "2010-09-09"
Description: GreenCloud AI account setup. Creates the access role, the instance role and the checkpoint bucket.

Parameters:
  PlatformAccountId:
    Type: String
    AllowedPattern: '^\d{12}$'
    Description: The AWS account ID that runs GreenCloud AI (the account of the IAM user in your .env).
  ExternalId:
    Type: String
    MinLength: 8
    Description: The External ID shown in GreenCloud AI under Settings (aws_external_id).
  BucketName:
    Type: String
    Default: ""
    Description: Leave empty to use greencloud-<account id>-<region>.

Conditions:
  UseGeneratedName: !Equals [!Ref BucketName, ""]

Resources:
  CheckpointBucket:
    Type: AWS::S3::Bucket
    Properties:
      BucketName: !If [UseGeneratedName, !Sub "greencloud-${AWS::AccountId}-${AWS::Region}", !Ref BucketName]
      PublicAccessBlockConfiguration:
        BlockPublicAcls: true
        BlockPublicPolicy: true
        IgnorePublicAcls: true
        RestrictPublicBuckets: true
      BucketEncryption:
        ServerSideEncryptionConfiguration:
          - ServerSideEncryptionByDefault:
              SSEAlgorithm: AES256
      LifecycleConfiguration:
        Rules:
          - Id: expire-run-data
            Status: Enabled
            ExpirationInDays: 30

  # The role your jobs' instances run as. It can only read and write the checkpoint bucket and pull images.
  InstanceRole:
    Type: AWS::IAM::Role
    Properties:
      AssumeRolePolicyDocument:
        Version: "2012-10-17"
        Statement:
          - Effect: Allow
            Principal:
              Service: ec2.amazonaws.com
            Action: sts:AssumeRole
      ManagedPolicyArns:
        - arn:aws:iam::aws:policy/AmazonEC2ContainerRegistryReadOnly
      Policies:
        - PolicyName: job-storage
          PolicyDocument:
            Version: "2012-10-17"
            Statement:
              - Effect: Allow
                Action: [s3:GetObject, s3:PutObject]
                Resource: !Sub "${CheckpointBucket.Arn}/*"
              - Effect: Allow
                Action: s3:ListBucket
                Resource: !GetAtt CheckpointBucket.Arn

  InstanceProfile:
    Type: AWS::IAM::InstanceProfile
    Properties:
      Roles:
        - !Ref InstanceRole

  # The role GreenCloud AI assumes. It can launch and stop only instances it tagged itself.
  AccessRole:
    Type: AWS::IAM::Role
    Properties:
      RoleName: GreenCloudAccess
      MaxSessionDuration: 3600
      AssumeRolePolicyDocument:
        Version: "2012-10-17"
        Statement:
          - Effect: Allow
            Principal:
              AWS: !Sub "arn:aws:iam::${PlatformAccountId}:root"
            Action: sts:AssumeRole
            Condition:
              StringEquals:
                sts:ExternalId: !Ref ExternalId
      Policies:
        - PolicyName: greencloud-access
          PolicyDocument:
            Version: "2012-10-17"
            Statement:
              - Sid: LaunchTaggedInstances
                Effect: Allow
                Action: ec2:RunInstances
                Resource: !Sub "arn:aws:ec2:*:${AWS::AccountId}:instance/*"
                Condition:
                  StringEquals:
                    aws:RequestTag/greencloud:managed: "true"
              - Sid: LaunchSupportingResources
                Effect: Allow
                Action: ec2:RunInstances
                Resource:
                  - !Sub "arn:aws:ec2:*:${AWS::AccountId}:network-interface/*"
                  - !Sub "arn:aws:ec2:*:${AWS::AccountId}:subnet/*"
                  - !Sub "arn:aws:ec2:*:${AWS::AccountId}:security-group/*"
                  - !Sub "arn:aws:ec2:*:${AWS::AccountId}:volume/*"
                  - !Sub "arn:aws:ec2:*:${AWS::AccountId}:spot-instances-request/*"
                  - "arn:aws:ec2:*::image/*"
              - Sid: TagOnLaunch
                Effect: Allow
                Action: ec2:CreateTags
                Resource:
                  - !Sub "arn:aws:ec2:*:${AWS::AccountId}:instance/*"
                  - !Sub "arn:aws:ec2:*:${AWS::AccountId}:volume/*"
                Condition:
                  StringEquals:
                    ec2:CreateAction: RunInstances
              - Sid: StopOnlyOurInstances
                Effect: Allow
                Action: ec2:TerminateInstances
                Resource: !Sub "arn:aws:ec2:*:${AWS::AccountId}:instance/*"
                Condition:
                  StringEquals:
                    ec2:ResourceTag/greencloud:managed: "true"
              - Sid: ReadOnlyDescribe
                Effect: Allow
                Action:
                  - ec2:DescribeInstances
                  - ec2:DescribeInstanceStatus
                  - ec2:DescribeImages
                  - ec2:DescribeSubnets
                  - ec2:DescribeSecurityGroups
                  - ec2:DescribeVpcs
                  - ec2:DescribeRegions
                Resource: "*"
              - Sid: HandInstanceRole
                Effect: Allow
                Action: iam:PassRole
                Resource: !GetAtt InstanceRole.Arn
                Condition:
                  StringEquals:
                    iam:PassedToService: ec2.amazonaws.com
              - Sid: SpotServiceLinkedRole
                Effect: Allow
                Action: iam:CreateServiceLinkedRole
                Resource: !Sub "arn:aws:iam::${AWS::AccountId}:role/aws-service-role/spot.amazonaws.com/AWSServiceRoleForEC2Spot"
                Condition:
                  StringEquals:
                    iam:AWSServiceName: spot.amazonaws.com
              - Sid: CheckpointBucketAccess
                Effect: Allow
                Action: [s3:GetObject, s3:PutObject]
                Resource: !Sub "${CheckpointBucket.Arn}/*"
              - Sid: CheckpointBucketList
                Effect: Allow
                Action: s3:ListBucket
                Resource: !GetAtt CheckpointBucket.Arn
              - Sid: LookUpPublicImages
                Effect: Allow
                Action: ssm:GetParameter
                Resource: "arn:aws:ssm:*::parameter/aws/service/*"

Outputs:
  RoleArn:
    Description: Paste this into GreenCloud AI (Settings) or AWS_ROLE_ARN in .env
    Value: !GetAtt AccessRole.Arn
  BucketName:
    Description: AWS_BUCKET in .env
    Value: !Ref CheckpointBucket
  InstanceProfileName:
    Description: AWS_INSTANCE_PROFILE in .env
    Value: !Ref InstanceProfile
```


Deploy it. The easiest way is **CloudShell**: click Actions, then Upload file, choose the YAML file, and run (use your account ID, region and External ID):


```powershell
aws cloudformation deploy --template-file greencloud-account-setup.yaml --stack-name greencloud --capabilities CAPABILITY_NAMED_IAM --region us-east-1 --parameter-overrides PlatformAccountId=123456789012 ExternalId=gc-ext-your-value
```

(Console alternative: CloudFormation, then Create stack, then Upload a template file, and fill in the three parameters. Tick the box that acknowledges it creates IAM resources.)

Read the results:


```powershell
aws cloudformation describe-stacks --stack-name greencloud --region us-east-1 --query "Stacks[0].Outputs" --output table
```

**Check:** you can see three outputs: `RoleArn`, `BucketName` and `InstanceProfileName`. Copy them for Step 6. Test that the platform user can assume the role:


```powershell
aws sts assume-role --role-arn arn:aws:iam::123456789012:role/GreenCloudAccess --role-session-name test --external-id gc-ext-your-value
```

It should print temporary credentials. `AccessDenied` means Step 2's policy is missing, or the External ID or account ID is wrong.

---

## 6. Step 4: Add the code

Create the files in this order. After the first three, run the check.

### 6.1 `userdata.py`: the startup script

Every instance runs this script when it boots. It starts Docker, runs your image, and reports to S3. Every value inserted into it is shell-quoted, so a strange image name can never run commands on the instance.


**`app/execution/userdata.py`**

```python
"""The startup script each instance runs. It starts the job, reports a heartbeat and any Spot interruption
warning to S3, and records the job's exit code. Every value is shell-quoted before it is inserted."""
from __future__ import annotations

import shlex

TEMPLATE = r'''#!/bin/bash
# GreenCloud AI job runner (generated).
set -u
RUN_ID=@@RUN_ID@@
ATTEMPT=@@ATTEMPT@@
BUCKET=@@BUCKET@@
BUCKET_REGION=@@BUCKET_REGION@@
IMAGE=@@IMAGE@@
START_PROGRESS=@@START_PROGRESS@@
GPU_FLAG=@@GPU_FLAG@@

AWS="aws --region ${BUCKET_REGION} --only-show-errors"
imds_token() { curl -s -X PUT http://169.254.169.254/latest/api/token -H "X-aws-ec2-metadata-token-ttl-seconds: 600"; }
IID=$(curl -s -H "X-aws-ec2-metadata-token: $(imds_token)" http://169.254.169.254/latest/meta-data/instance-id)
RUN_URI="s3://${BUCKET}/runs/${RUN_ID}"
INST_URI="s3://${BUCKET}/instances/${IID}"

dnf install -y docker >/dev/null 2>&1
systemctl start docker

if [[ "${IMAGE}" == *.dkr.ecr.*.amazonaws.com/* ]]; then
  ECR_HOST="${IMAGE%%/*}"
  ECR_REGION="${ECR_HOST#*.dkr.ecr.}"
  ECR_REGION="${ECR_REGION%%.*}"
  aws ecr get-login-password --region "${ECR_REGION}" | docker login --username AWS --password-stdin "${ECR_HOST}"
fi

# Background watcher: heartbeat every 30 seconds, and pass the Spot interruption warning on to the job.
(
  while true; do
    date -u +%FT%TZ | ${AWS} s3 cp - "${INST_URI}/heartbeat"
    if curl -sf -H "X-aws-ec2-metadata-token: $(imds_token)" http://169.254.169.254/latest/meta-data/spot/instance-action >/dev/null; then
      touch /tmp/interrupted
      date -u +%FT%TZ | ${AWS} s3 cp - "${INST_URI}/notice"
      docker kill --signal=SIGTERM job >/dev/null 2>&1
    fi
    sleep 30
  done
) &

docker run --name job ${GPU_FLAG} \
  -e GC_RUN_ID="${RUN_ID}" -e GC_ATTEMPT="${ATTEMPT}" \
  -e GC_CHECKPOINT_URI="${RUN_URI}/" -e GC_START_PROGRESS="${START_PROGRESS}" \
  "${IMAGE}"
CODE=$?

# After an interruption warning, AWS reclaims the instance. Do not report an exit code for that.
if [ -f /tmp/interrupted ]; then
  exit 0
fi
echo "${CODE}" | ${AWS} s3 cp - "${INST_URI}/exit_code"
shutdown -h now
'''


def build_user_data(*, run_id: int, attempt: int, bucket: str, bucket_region: str, image: str,
                    start_progress: float, gpu: bool = False) -> str:
    values = {
        "@@RUN_ID@@": str(int(run_id)),
        "@@ATTEMPT@@": str(int(attempt)),
        "@@BUCKET@@": shlex.quote(bucket),
        "@@BUCKET_REGION@@": shlex.quote(bucket_region),
        "@@IMAGE@@": shlex.quote(image),
        "@@START_PROGRESS@@": shlex.quote(f"{float(start_progress):.4f}"),
        "@@GPU_FLAG@@": shlex.quote("--gpus all" if gpu else ""),
    }
    script = TEMPLATE
    for placeholder, value in values.items():
        script = script.replace(placeholder, value)
    return script
```


### 6.2 `aws_provider.py`: the real AWS provider

It implements the same interface as the simulated cloud, so the run manager from chunk 5 needs no changes. The part that deserves attention is `classify()`: it turns what EC2 and S3 report into the states the run manager understands, including telling a Spot interruption apart from a normal shutdown. A just-launched instance that EC2 cannot see yet counts as running for 90 seconds, because EC2 is eventually consistent and would otherwise look like a lost instance.


**`app/execution/aws_provider.py`**

```python
"""The real AWS provider. It implements the same interface as FakeCloud, so the run manager is unchanged.

Handles look like "eu-north-1:i-0abc..." so every later call knows which region to talk to.
S3 layout (inside your checkpoint bucket):
    runs/<run id>/progress.json        written by the job: {"progress": 0.42}   (see the checkpoint contract)
    instances/<instance id>/heartbeat  written by the runner every 30 s
    instances/<instance id>/notice     written when AWS warns of an interruption
    instances/<instance id>/exit_code  written when the job exits on its own
"""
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
CAPACITY_CODES = {"InsufficientInstanceCapacity", "InsufficientCapacity", "SpotMaxPriceTooLow",
                  "MaxSpotInstanceCountExceeded", "VcpuLimitExceeded", "InstanceLimitExceeded", "Unsupported"}
NOT_FOUND = {"InvalidInstanceID.NotFound", "InvalidInstanceID.Malformed"}
LAUNCH_GRACE = timedelta(seconds=90)        # EC2 can take a moment before it can describe a new instance
AL2023_PARAM = "/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-x86_64"
_END_RE = re.compile(r"\((\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) GMT\)")


class AwsConnectionError(Exception):
    """Something is wrong with the AWS setup (role, bucket, image). The message is safe to show."""


@dataclass
class AwsConfig:
    bucket: str
    instance_profile: str
    bucket_region: str = "us-east-1"
    role_arn: str = ""
    external_id: str = ""
    regions: list = field(default_factory=lambda: list(REGIONS))
    ami_ssm_param: str = AL2023_PARAM
    gpu_ami_ssm_param: str = ""             # set this to use GPU instance types
    root_volume_gb: int = 30                # 0 = keep the image's default disk size


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _naive(dt: datetime) -> datetime:
    return dt.astimezone(timezone.utc).replace(tzinfo=None) if dt.tzinfo else dt


def _split(handle: str):
    region, iid = handle.split(":", 1)
    return region, iid


def _end_time(inst):
    m = _END_RE.search((inst or {}).get("StateTransitionReason", "") or "")
    return datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S") if m else None


def classify(inst: dict | None, exit_code: int | None, exit_at: datetime | None = None) -> InstanceInfo:
    """Turns what EC2 and S3 say into the states the run manager understands. Pure, so it is easy to test."""
    if exit_code is not None:                                   # the job ended on its own
        return InstanceInfo("finished" if exit_code == 0 else "failed", exit_at or _end_time(inst))
    if inst is None:
        return InstanceInfo("missing")
    if inst["State"]["Name"] in ("pending", "running"):
        return InstanceInfo("running")
    code = (inst.get("StateReason") or {}).get("Code", "") or ""
    if code.startswith("Server.SpotInstance"):                  # AWS took the Spot capacity back
        return InstanceInfo("interrupted", _end_time(inst))
    return InstanceInfo("terminated", _end_time(inst))          # stopped by us, the console, or an error


class AwsProvider(CloudProvider):
    def __init__(self, cfg: AwsConfig, clock=None, session=None):
        self.cfg, self.clock = cfg, clock or _utcnow
        self._base = session or boto3.Session()
        self._assumed, self._expiry = None, datetime.min
        self._clients: dict = {}
        self._ami_cache: dict = {}
        self._recent: dict = {}

    @property
    def now(self) -> datetime:                                   # lets make_manager use this like FakeCloud
        return self.clock()

    # ---- credentials and clients ----
    def _session(self):
        if not self.cfg.role_arn:
            return self._base
        if self._assumed is None or self.now >= self._expiry - timedelta(minutes=5):
            args = {"RoleArn": self.cfg.role_arn, "RoleSessionName": "greencloud-ai", "DurationSeconds": 3600}
            if self.cfg.external_id:
                args["ExternalId"] = self.cfg.external_id
            try:
                c = self._base.client("sts").assume_role(**args)["Credentials"]
            except (ClientError, BotoCoreError) as e:
                raise AwsConnectionError(f"Could not assume the AWS role. Check the role ARN and External ID. ({e})") from e
            self._assumed = boto3.Session(aws_access_key_id=c["AccessKeyId"], aws_secret_access_key=c["SecretAccessKey"],
                                          aws_session_token=c["SessionToken"])
            self._expiry, self._clients = _naive(c["Expiration"]), {}
        return self._assumed

    def _client(self, service: str, region: str):
        session = self._session()                                # may refresh credentials and clear the cache
        key = (service, region)
        if key not in self._clients:
            self._clients[key] = session.client(service, region_name=region)
        return self._clients[key]

    def _s3(self):
        return self._client("s3", self.cfg.bucket_region)

    def _ami(self, region: str, instance_type: str) -> str:
        gpu = instance_type.split(".")[0].startswith(("g", "p"))
        param = self.cfg.gpu_ami_ssm_param if gpu else self.cfg.ami_ssm_param
        if not param:
            raise CapacityError("No GPU image is configured. Set AWS_GPU_AMI_SSM_PARAM, or choose a CPU workload.")
        if (region, param) not in self._ami_cache:
            try:
                self._ami_cache[(region, param)] = self._client("ssm", region).get_parameter(Name=param)["Parameter"]["Value"]
            except (ClientError, BotoCoreError) as e:
                raise AwsConnectionError(f"Could not look up the machine image '{param}' in {region}. ({e})") from e
        return self._ami_cache[(region, param)]

    # ---- CloudProvider interface ----
    def launch(self, req: LaunchRequest) -> str:
        ec2 = self._client("ec2", req.region)
        tags = [{"Key": TAG_MANAGED, "Value": "true"}, {"Key": TAG_RUN, "Value": str(req.run_id)},
                {"Key": TAG_ATTEMPT, "Value": str(req.attempt_number)},
                {"Key": "Name", "Value": f"greencloud-run{req.run_id}-a{req.attempt_number}"}]
        gpu = req.instance_type.split(".")[0].startswith(("g", "p"))
        params = {
            "ImageId": self._ami(req.region, req.instance_type), "InstanceType": req.instance_type,
            "MinCount": 1, "MaxCount": 1, "ClientToken": req.token[:64],
            "IamInstanceProfile": {"Name": self.cfg.instance_profile},
            "InstanceInitiatedShutdownBehavior": "terminate",
            "MetadataOptions": {"HttpTokens": "required", "HttpPutResponseHopLimit": 2, "HttpEndpoint": "enabled"},
            "TagSpecifications": [{"ResourceType": "instance", "Tags": tags}, {"ResourceType": "volume", "Tags": tags[:3]}],
            "UserData": build_user_data(run_id=req.run_id, attempt=req.attempt_number, bucket=self.cfg.bucket,
                                        bucket_region=self.cfg.bucket_region, image=req.image,
                                        start_progress=req.start_progress, gpu=gpu),
        }
        if self.cfg.root_volume_gb:
            params["BlockDeviceMappings"] = [{"DeviceName": "/dev/xvda", "Ebs": {
                "VolumeSize": self.cfg.root_volume_gb, "VolumeType": "gp3", "DeleteOnTermination": True}}]
        if req.purchase == "Spot":
            params["InstanceMarketOptions"] = {"MarketType": "spot", "SpotOptions": {
                "SpotInstanceType": "one-time", "InstanceInterruptionBehavior": "terminate"}}
        try:
            iid = ec2.run_instances(**params)["Instances"][0]["InstanceId"]
        except ClientError as e:
            code = e.response["Error"]["Code"]
            if code in CAPACITY_CODES:
                raise CapacityError(f"{req.purchase} capacity unavailable for {req.instance_type} in {req.region} ({code})") from e
            raise AwsConnectionError(f"AWS refused to launch the instance ({code}): {e.response['Error'].get('Message', '')}") from e
        handle = f"{req.region}:{iid}"
        self._recent[handle] = self.now
        return handle

    def describe(self, handle: str) -> InstanceInfo:
        region, iid = _split(handle)
        inst = None
        try:
            res = self._client("ec2", region).describe_instances(InstanceIds=[iid])["Reservations"]
            inst = res[0]["Instances"][0] if res else None
        except ClientError as e:
            if e.response["Error"]["Code"] not in NOT_FOUND:
                raise
            if self.now - self._recent.get(handle, datetime.min) < LAUNCH_GRACE:
                return InstanceInfo("running")                   # just launched, EC2 has not caught up yet
        code, at = self._exit_code(iid)
        return classify(inst, code, at)

    def terminate(self, handle: str) -> None:
        region, iid = _split(handle)
        try:
            self._client("ec2", region).terminate_instances(InstanceIds=[iid])
        except ClientError as e:
            if e.response["Error"]["Code"] not in NOT_FOUND:
                raise

    def notice(self, handle: str) -> bool:
        return self._head(f"instances/{_split(handle)[1]}/notice") is not None

    def heartbeat(self, handle: str):
        return self._head(f"instances/{_split(handle)[1]}/heartbeat")

    def latest_checkpoint(self, run_id: int):
        try:
            body = self._s3().get_object(Bucket=self.cfg.bucket, Key=f"runs/{run_id}/progress.json")["Body"].read()
            return min(1.0, max(0.0, float(json.loads(body)["progress"])))
        except ClientError as e:
            if e.response["Error"]["Code"] in ("NoSuchKey", "404"):
                return None
            raise
        except (ValueError, KeyError, TypeError):
            log.warning("Ignoring unreadable progress.json for run %s", run_id)
            return None

    def list_running(self):
        out = []
        for region in self.cfg.regions:
            try:
                pages = self._client("ec2", region).get_paginator("describe_instances").paginate(Filters=[
                    {"Name": f"tag:{TAG_MANAGED}", "Values": ["true"]},
                    {"Name": "instance-state-name", "Values": ["pending", "running"]}])
                for page in pages:
                    for r in page["Reservations"]:
                        for i in r["Instances"]:
                            tags = {t["Key"]: t["Value"] for t in i.get("Tags", [])}
                            if TAG_RUN in tags:
                                out.append((f"{region}:{i['InstanceId']}", int(tags[TAG_RUN]), _naive(i["LaunchTime"])))
            except (ClientError, BotoCoreError) as e:
                log.warning("Could not list instances in %s: %s", region, e)
        return out

    # ---- S3 helpers ----
    def _head(self, key: str):
        try:
            return _naive(self._s3().head_object(Bucket=self.cfg.bucket, Key=key)["LastModified"])
        except ClientError as e:
            if e.response["Error"]["Code"] in ("404", "NoSuchKey", "NotFound"):
                return None
            raise

    def _exit_code(self, iid: str):
        try:
            o = self._s3().get_object(Bucket=self.cfg.bucket, Key=f"instances/{iid}/exit_code")
            return int(o["Body"].read().strip()), _naive(o["LastModified"])
        except ClientError as e:
            if e.response["Error"]["Code"] in ("NoSuchKey", "404"):
                return None, None
            raise
        except ValueError:
            return None, None


def check_connection(cfg: AwsConfig) -> None:
    """Used by Settings: proves the role can be assumed and the bucket and EC2 are reachable."""
    p = AwsProvider(cfg)
    try:
        p._s3().head_bucket(Bucket=cfg.bucket)
        p._client("ec2", cfg.regions[0]).describe_instances(MaxResults=5)
    except (ClientError, BotoCoreError) as e:
        raise AwsConnectionError(f"The role was assumed, but a check failed. ({e})") from e
```


### 6.3 `monitor.py`: checking all runs


**`app/execution/monitor.py`**

```python
"""Background checks. They take a function that returns the run manager for an organization, so the
same code works with the simulated cloud in tests and with real AWS in production."""
from __future__ import annotations

import logging

from sqlalchemy import select

from ..models.core import Workload
from ..models.execution import ExecutionRun
from .states import ACTIVE

log = logging.getLogger(__name__)


def monitor_all(session, manager_for_org, org_id: int | None = None) -> int:
    """Ticks every active run once. One broken run never stops the others."""
    stmt = (select(ExecutionRun.id, Workload.org_id).join(Workload, Workload.run_id == ExecutionRun.id)
            .where(ExecutionRun.status.in_(ACTIVE)))
    if org_id is not None:
        stmt = stmt.where(Workload.org_id == org_id)
    checked = 0
    for run_id, run_org in session.execute(stmt).all():
        try:
            manager_for_org(run_org).tick(run_id)
            checked += 1
        except Exception:
            log.exception("Monitoring run %s failed", run_id)
    return checked


def reap_all(session, manager_for_org) -> int:
    """Terminates instances that belong to no active run. Each distinct cloud is scanned once."""
    killed, seen = 0, set()
    for (org_id,) in session.execute(select(Workload.org_id).distinct()).all():
        try:
            mgr = manager_for_org(org_id)
            if id(mgr.cloud) in seen:
                continue
            seen.add(id(mgr.cloud))
            killed += mgr.reap()
        except Exception:
            log.exception("Reaping for organization %s failed", org_id)
    return killed
```


**Check:** `python -c "import app.execution.aws_provider, app.execution.monitor; print('ok')"` prints `ok`.

### 6.4 Wire it into the API

**Settings.** Add these lines inside the `Settings` class in `app/config.py`:


```python
    aws_bucket: str = ""
    aws_bucket_region: str = "us-east-1"
    aws_instance_profile: str = ""
    aws_role_arn: str = ""
    aws_external_id: str = ""
    aws_gpu_ami_ssm_param: str = ""
```

**Safe image names.** In `app/api/schemas.py`, in `WorkloadIn`, replace the `image` line with this one. It allows only normal image names, as a second layer of protection on top of the quoting:


```python
    image: str = Field(min_length=1, max_length=300, pattern=r"^[A-Za-z0-9][A-Za-z0-9._\-/:@]*$")
```

**Pass the organization to `get_cloud`.** In `app/api/routers/workloads.py`, use find and replace (there are exactly two matches, in `approve` and `cancel`):


```text
find:     make_manager(db, get_cloud())
replace:  make_manager(db, get_cloud(db, user.org_id))
```

Replace the whole of **`app/api/deps.py`**. It now chooses between the simulated cloud and AWS, and builds one AWS provider per role:


**`app/api/deps.py`**

```python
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
    """One session per request. Endpoints call db.commit() themselves; anything uncommitted is discarded."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


_cloud: FakeCloud | None = None
_aws: dict = {}


def _aws_cloud(db: Session | None, org_id: int | None) -> AwsProvider:
    if not settings.aws_bucket or not settings.aws_instance_profile:
        raise ApiError(503, "AWS is not configured. Set AWS_BUCKET and AWS_INSTANCE_PROFILE in .env.", "aws_not_configured")
    role, external = settings.aws_role_arn, settings.aws_external_id
    if db is not None and org_id is not None:                  # a connected organization's own role wins
        s = org_settings(db, org_id)
        if s.aws_connected and s.aws_role_arn:
            role, external = s.aws_role_arn, s.aws_external_id
    if (role, external) not in _aws:
        _aws[(role, external)] = AwsProvider(AwsConfig(
            bucket=settings.aws_bucket, instance_profile=settings.aws_instance_profile,
            bucket_region=settings.aws_bucket_region, role_arn=role, external_id=external,
            gpu_ami_ssm_param=settings.aws_gpu_ami_ssm_param), clock=utcnow)
    return _aws[(role, external)]


def get_cloud(db: Session | None = None, org_id: int | None = None):
    """The cloud the run manager talks to: simulated for development, real AWS when CLOUD_PROVIDER=aws."""
    global _cloud
    if settings.cloud_provider == "aws":
        return _aws_cloud(db, org_id)
    if settings.cloud_provider != "fake":
        raise ApiError(501, "CLOUD_PROVIDER must be 'fake' or 'aws'.", "not_implemented")
    if _cloud is None:
        _cloud = FakeCloud(utcnow())
    return _cloud


def fake_cloud() -> FakeCloud:
    """For the /dev endpoints, which only make sense with the simulated cloud."""
    if settings.cloud_provider != "fake":
        raise ApiError(404, "Development endpoints only exist when CLOUD_PROVIDER=fake.", "not_found")
    return get_cloud()


def make_manager(db: Session, cloud) -> RunManager:
    return RunManager(db, cloud, OptimizerPlacements(db), clock=lambda: cloud.now)
```


Replace the whole of **`app/api/routers/admin.py`**. Three things changed from chunk 6: the AWS role check is now real when `CLOUD_PROVIDER=aws`, the `/dev` endpoints refuse to work against real AWS, and there is a new `POST /admin/monitor` that checks your runs on demand:


**`app/api/routers/admin.py`**

```python
import re
from math import ceil

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from ...collectors.config import REGIONS
from ...config import settings
from ...execution.aws_provider import AwsConfig, AwsConnectionError, check_connection
from ...execution.monitor import monitor_all
from ...execution import states as S
from ...models.core import AuditLog, User, Workload
from ...models.execution import ExecutionRun
from ..audit import audit
from ..deps import fake_cloud, get_cloud, get_db, make_manager
from ..errors import ApiError
from ..helpers import detail, org_settings
from ..schemas import (AdvanceIn, AuditOut, AwsVerifyIn, CreateUserIn, SettingsIn, SettingsOut,
                       UserOut, WorkloadDetail)
from ..security import current_user, hash_password, require_admin

router = APIRouter(tags=["admin"])
ARN = re.compile(r"^arn:aws:iam::\d{12}:role/[\w+=,.@\-/]+$")


def _settings_out(s) -> SettingsOut:
    return SettingsOut.model_validate({
        "budget": s.budget, "default_mode": s.default_mode, "regions": s.regions or [],
        "aws_connected": s.aws_connected, "aws_role_arn": s.aws_role_arn, "aws_external_id": s.aws_external_id})


@router.get("/settings", response_model=SettingsOut)
def get_settings(db: Session = Depends(get_db), user: User = Depends(current_user)):
    s = org_settings(db, user.org_id)
    db.commit()
    return _settings_out(s)


@router.put("/settings", response_model=SettingsOut)
def put_settings(body: SettingsIn, db: Session = Depends(get_db), admin: User = Depends(require_admin)):
    unknown = [r for r in body.regions if r not in REGIONS]
    if unknown:
        raise ApiError(422, f"Unknown region(s): {', '.join(unknown)}.", "bad_region")
    s = org_settings(db, admin.org_id)
    s.budget, s.default_mode, s.regions = body.budget, body.default_mode, body.regions
    audit(db, admin, "settings.update", admin.org_id)
    db.commit()
    return _settings_out(s)


@router.post("/settings/aws/verify", response_model=SettingsOut)
def verify_aws(body: AwsVerifyIn, db: Session = Depends(get_db), admin: User = Depends(require_admin)):
    if not ARN.match(body.role_arn.strip()):
        raise ApiError(422, "Enter a valid role ARN, like arn:aws:iam::123456789012:role/GreenCloudAccess.", "bad_arn")
    s = org_settings(db, admin.org_id)
    if settings.cloud_provider == "aws":                       # a real check: assume the role, reach S3 and EC2
        try:
            check_connection(AwsConfig(bucket=settings.aws_bucket, instance_profile=settings.aws_instance_profile,
                                       bucket_region=settings.aws_bucket_region, role_arn=body.role_arn.strip(),
                                       external_id=s.aws_external_id))
        except AwsConnectionError as e:
            raise ApiError(422, str(e), "aws_unreachable")
    s.aws_role_arn, s.aws_connected = body.role_arn.strip(), True
    audit(db, admin, "aws.connect", s.aws_role_arn)
    db.commit()
    return _settings_out(s)


@router.get("/admin/users", response_model=list[UserOut])
def list_users(db: Session = Depends(get_db), admin: User = Depends(require_admin)):
    users = db.scalars(select(User).where(User.org_id == admin.org_id).order_by(User.id))
    return [UserOut.model_validate({"id": u.id, "email": u.email, "role": u.role, "org_id": u.org_id}) for u in users]


@router.post("/admin/users", response_model=UserOut, status_code=201)
def create_user(body: CreateUserIn, db: Session = Depends(get_db), admin: User = Depends(require_admin)):
    email = body.email.strip().lower()
    if db.scalar(select(User).where(User.email == email)):
        raise ApiError(409, "An account with this email already exists.", "email_taken")
    u = User(email=email, password_hash=hash_password(body.password), role=body.role, org_id=admin.org_id)
    db.add(u)
    db.flush()
    audit(db, admin, "user.create", email, {"role": body.role})
    db.commit()
    return UserOut.model_validate({"id": u.id, "email": u.email, "role": u.role, "org_id": u.org_id})


@router.get("/admin/audit", response_model=list[AuditOut])
def audit_log(limit: int = 50, db: Session = Depends(get_db), admin: User = Depends(require_admin)):
    emails = {u.id: u.email for u in db.scalars(select(User).where(User.org_id == admin.org_id))}
    rows = db.scalars(select(AuditLog).where(AuditLog.org_id == admin.org_id)
                      .order_by(AuditLog.id.desc()).limit(min(max(limit, 1), 200)))
    return [AuditOut.model_validate({"id": a.id, "user_email": emails.get(a.user_id), "action": a.action,
                                     "target": a.target, "detail": a.detail, "created_at": a.created_at}) for a in rows]


# ---- development only: lets you watch a run finish or get interrupted in the simulated cloud ----
@router.post("/dev/advance")
def dev_advance(body: AdvanceIn, db: Session = Depends(get_db), admin: User = Depends(require_admin)):
    cloud = fake_cloud()
    mgr = make_manager(db, cloud)
    ids = list(db.scalars(select(ExecutionRun.id).join(Workload, Workload.run_id == ExecutionRun.id)
                          .where(Workload.org_id == admin.org_id, ExecutionRun.status.in_(S.ACTIVE))))
    left = body.hours
    for _ in range(ceil(body.hours / 0.25)):
        step = min(0.25, left)
        cloud.advance(step)
        left -= step
        for rid in ids:
            mgr.tick(rid)
    db.commit()
    return {"simulated_time": cloud.now.isoformat() + "Z", "runs_checked": len(ids)}


@router.post("/dev/interrupt/{wid}", response_model=WorkloadDetail)
def dev_interrupt(wid: int, db: Session = Depends(get_db), admin: User = Depends(require_admin)):
    w = db.get(Workload, wid)
    if w is None or w.org_id != admin.org_id or not w.run_id:
        raise ApiError(404, "No running workload with that id.", "not_found")
    cloud = fake_cloud()
    mgr = make_manager(db, cloud)
    att = mgr._active(db.get(ExecutionRun, w.run_id))
    if att is None or att.purchase != "Spot":
        raise ApiError(409, "Only a running Spot instance can be interrupted.", "not_interruptible")
    cloud.interrupt_in(att.instance_id, 0)
    cloud.advance(0)
    mgr.tick(w.run_id)
    db.commit()
    return detail(db, w)


@router.post("/admin/monitor")
def monitor_now(db: Session = Depends(get_db), admin: User = Depends(require_admin)):
    """Checks every active run in your organization once. The background task does this every minute."""
    n = monitor_all(db, lambda org_id: make_manager(db, get_cloud(db, org_id)), org_id=admin.org_id)
    db.commit()
    return {"runs_checked": n}
```


Replace the whole of **`app/main.py`** (it adds a clean JSON error for AWS problems):


**`app/main.py`**

```python
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from .api.errors import ApiError
from .api.routers import admin, auth, insights, workloads
from .config import settings
from .execution.aws_provider import AwsConnectionError
from .scheduler.models import NoEligibleInstance, NoFeasiblePlan, SchedulerError

app = FastAPI(title="GreenCloud AI")

app.add_middleware(
    CORSMiddleware,
    allow_origins=[o.strip() for o in settings.cors_origins.split(",") if o.strip()],
    allow_credentials=True, allow_methods=["*"], allow_headers=["*"])


@app.exception_handler(ApiError)
async def api_error(request: Request, e: ApiError):
    return JSONResponse(status_code=e.status, content={"detail": e.detail, "code": e.code})


@app.exception_handler(SchedulerError)
async def scheduler_error(request: Request, e: SchedulerError):
    body = {"detail": str(e), "code": "no_eligible_instance" if isinstance(e, NoEligibleInstance)
            else "no_feasible_plan" if isinstance(e, NoFeasiblePlan) else "scheduler_error"}
    if isinstance(e, NoFeasiblePlan) and e.earliest_finish:
        body["earliest_finish"] = e.earliest_finish.isoformat()
    return JSONResponse(status_code=422, content=body)


@app.exception_handler(AwsConnectionError)
async def aws_error(request: Request, e: AwsConnectionError):
    return JSONResponse(status_code=502, content={"detail": str(e), "code": "aws_error"})


@app.exception_handler(RequestValidationError)
async def validation_error(request: Request, e: RequestValidationError):
    fields = {}
    for err in e.errors():
        loc = [str(x) for x in err["loc"] if x not in ("body", "query", "path")]
        fields[".".join(loc) or "body"] = err["msg"].removeprefix("Value error, ")
    return JSONResponse(status_code=422, content={
        "detail": "Please check the highlighted fields.", "code": "validation_error", "fields": fields})


@app.get("/health")
def health():
    return {"status": "ok"}


for r in (auth.router, workloads.router, insights.router, admin.router):
    app.include_router(r)
```


Replace the whole of **`app/execution/tasks.py`** (the background tasks now work per organization and only run with real AWS):


**`app/execution/tasks.py`**

```python
"""Celery tasks. Add them to beat_schedule once CLOUD_PROVIDER=aws (see the guide)."""
import logging

from ..api.deps import get_cloud, make_manager
from ..celery_app import celery
from ..config import settings
from ..db import SessionLocal
from .monitor import monitor_all, reap_all

log = logging.getLogger(__name__)


def _skip() -> bool:
    if settings.cloud_provider != "aws":                   # the simulated cloud only exists inside the API process
        log.info("Background monitoring is only used with CLOUD_PROVIDER=aws")
        return True
    return False


@celery.task
def monitor_runs():
    if _skip():
        return 0
    with SessionLocal.begin() as s:
        return monitor_all(s, lambda org_id: make_manager(s, get_cloud(s, org_id)))


@celery.task
def reap_orphans():
    if _skip():
        return 0
    with SessionLocal.begin() as s:
        return reap_all(s, lambda org_id: make_manager(s, get_cloud(s, org_id)))
```


### 6.5 The one-instance smoke test script


**`app/execution/aws_smoke.py`**

```python
"""Launch ONE small instance on real AWS, watch it, and always clean up.

    python -m app.execution.aws_smoke
    python -m app.execution.aws_smoke --region eu-north-1 --instance t3.small --purchase Spot

Cost: a few cents. The instance is terminated when the job ends, on timeout, or when you press Ctrl+C.
The default job (a tiny public image) exits straight away, which proves the full launch -> run -> finish path."""
import argparse
import time

from ..config import settings
from .aws_provider import AwsConfig, AwsProvider
from .datatypes import LaunchRequest

DONE = ("finished", "failed", "interrupted", "terminated", "missing")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--region", default="us-east-1")
    p.add_argument("--instance", default="t3.small")
    p.add_argument("--purchase", default="On-demand", choices=["On-demand", "Spot"])
    p.add_argument("--image", default="public.ecr.aws/docker/library/busybox:latest")
    p.add_argument("--timeout-min", type=float, default=10)
    a = p.parse_args()

    cfg = AwsConfig(bucket=settings.aws_bucket, instance_profile=settings.aws_instance_profile,
                    bucket_region=settings.aws_bucket_region, role_arn=settings.aws_role_arn,
                    external_id=settings.aws_external_id, gpu_ami_ssm_param=settings.aws_gpu_ami_ssm_param)
    aws = AwsProvider(cfg)
    run_id = int(time.time()) % 1_000_000_000
    req = LaunchRequest(run_id, 1, a.region, a.instance, a.purchase, 0.0, 1.0, True, a.image, f"smoke-{run_id}")

    print(f"Launching {a.purchase} {a.instance} in {a.region} ...")
    handle = aws.launch(req)
    print("Launched:", handle)
    try:
        started, last = time.time(), None
        while time.time() - started < a.timeout_min * 60:
            info = aws.describe(handle)
            hb = aws.heartbeat(handle)
            line = f"{info.state}" + (f", last heartbeat {hb:%H:%M:%S} UTC" if hb else ", no heartbeat yet")
            if line != last:
                print(f"  {time.time() - started:5.0f}s  {line}")
                last = line
            if info.state in DONE:
                print("Result:", info.state)
                break
            time.sleep(15)
        else:
            print("Timed out waiting for the job.")
    finally:
        aws.terminate(handle)
        print("Terminated", handle, "(always done, so nothing keeps billing)")
        time.sleep(3)
        left = [h for h, _, _ in aws.list_running() if h == handle]
        print("Still running:", left or "none")


if __name__ == "__main__":
    main()
```


**Check:** `python -c "from app.main import app; print(len(app.openapi()['paths']), 'paths')"` prints `22 paths` (one more than before: `/admin/monitor`).

---

## 7. Step 5: Tests

**What and why.** The AWS tests run against a mock AWS, so they cost nothing and need no internet. They check launching (including Spot), tagging, finding only your own instances, exit codes, heartbeats, notices, checkpoints, the grace period for new instances, role credentials being cached and refreshed, capacity errors versus real errors, and the classification of every way an instance can end.

Install the mock AWS library (optional, but without it the 13 AWS provider tests do not run):


```powershell
pip install "moto[ec2,s3,sts,iam,ssm]"
```

Create **`tests/test_userdata.py`**:


**`tests/test_userdata.py`**

```python
import subprocess

from app.execution.userdata import build_user_data


def script(**kw):
    base = dict(run_id=7, attempt=2, bucket="gc-bucket", bucket_region="eu-north-1",
                image="ghcr.io/team/bert:1.4", start_progress=0.25, gpu=False)
    return build_user_data(**{**base, **kw})


def bash_ok(text):
    return subprocess.run(["bash", "-n"], input=text, text=True, capture_output=True)


def test_script_is_valid_bash():
    r = bash_ok(script())
    assert r.returncode == 0, r.stderr


def test_values_are_inserted_and_quoted():
    s = script()
    assert "RUN_ID=7" in s and "ATTEMPT=2" in s and "BUCKET=gc-bucket" in s
    assert "START_PROGRESS=0.2500" in s and "GPU_FLAG=''" in s


def test_dangerous_image_name_cannot_inject_commands():
    s = script(image="x; rm -rf / #")
    assert "IMAGE='x; rm -rf / #'" in s                 # one quoted word, never executed
    assert bash_ok(s).returncode == 0


def test_gpu_flag_and_ecr_login_and_interruption_handling_present():
    s = script(gpu=True)
    assert "GPU_FLAG='--gpus all'" in s
    assert "ecr get-login-password" in s and "spot/instance-action" in s
    assert "/tmp/interrupted" in s and "exit_code" in s and "shutdown -h now" in s
```


Create **`tests/test_monitor.py`**:


**`tests/test_monitor.py`**

```python
from datetime import datetime, timedelta
from types import SimpleNamespace

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.db import Base
from app.execution.datatypes import LaunchRequest, Placement
from app.execution.fake import FakeCloud
from app.execution.manager import RunManager
from app.execution.monitor import monitor_all, reap_all
from app.models.core import Organization, User, Workload
from app.models.execution import ExecutionRun

NOW = datetime(2026, 10, 26, 10, 0)
SPOT = Placement("eu-north-1", "g5.xlarge", "Spot", 0.5, 1.0)


def stub(run, remaining_h, pref, now):
    return [SPOT]


def setup(n_orgs=2):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    s = Session(engine)
    cloud = FakeCloud(NOW)
    mgrs = {}
    for i in range(1, n_orgs + 1):
        org = Organization(name=f"org{i}")
        s.add(org)
        s.flush()
        user = User(email=f"u{i}@x.com", password_hash="x", org_id=org.id)
        s.add(user)
        s.flush()
        run = ExecutionRun(workload_name="job", image="img", deadline=NOW + timedelta(hours=30), duration_h=6)
        s.add(run)
        s.flush()
        s.add(Workload(org_id=org.id, user_id=user.id, name="job", image="img", workload_type="ML training",
                       mode="Balanced", duration_h=6, deadline=run.deadline, min_vcpu=4, min_memory_gb=16,
                       min_gpus=1, run_id=run.id))
        mgrs[org.id] = RunManager(s, cloud, stub, clock=lambda: cloud.now, notify=lambda *a: None)
        mgrs[org.id].start(run.id)
    return s, cloud, mgrs


def test_monitor_ticks_every_active_run():
    s, cloud, mgrs = setup()
    cloud.advance(6)
    assert monitor_all(s, lambda org: mgrs[org]) == 2
    assert {r.status for r in s.query(ExecutionRun)} == {"Completed"}
    assert monitor_all(s, lambda org: mgrs[org]) == 0              # nothing active any more


def test_monitor_can_be_limited_to_one_organization():
    s, cloud, mgrs = setup()
    cloud.advance(6)
    assert monitor_all(s, lambda org: mgrs[org], org_id=1) == 1


def test_one_broken_run_does_not_stop_the_others():
    s, cloud, mgrs = setup()
    cloud.advance(6)

    def manager_for(org):
        if org == 1:
            raise RuntimeError("AWS role expired")
        return mgrs[org]

    assert monitor_all(s, manager_for) == 1
    assert s.query(ExecutionRun).filter_by(status="Completed").count() == 1


def test_reaper_scans_each_cloud_once_and_kills_orphans():
    s, cloud, mgrs = setup()
    cloud.launch(LaunchRequest(999, 1, "us-east-2", "g5.xlarge", "Spot", 0, 6, True, "img", "orphan"))
    cloud.advance(0.2)
    assert reap_all(s, lambda org: mgrs[org]) == 1                 # both orgs share one cloud: scanned once
```


Create **`tests/test_aws_provider.py`**:


**`tests/test_aws_provider.py`**

```python
"""Tests the AWS provider against a mock AWS (moto). Skipped if moto is not installed:
    pip install "moto[ec2,s3,sts,iam,ssm]"
"""
from datetime import datetime, timedelta, timezone

import boto3
import pytest
from botocore.exceptions import ClientError

pytest.importorskip("moto")
from moto import mock_aws  # noqa: E402

from app.execution.aws_provider import (AwsConfig, AwsConnectionError, AwsProvider, check_connection,  # noqa: E402
                                        classify)
from app.execution.datatypes import CapacityError, LaunchRequest  # noqa: E402

REGION = "eu-north-1"


def utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Clock:
    def __init__(self):
        self.now = datetime(2026, 10, 26, 10, 0)

    def __call__(self):
        return self.now


def req(purchase="Spot", itype="t3.large", token="run7-attempt1"):
    return LaunchRequest(7, 1, REGION, itype, purchase, 0.0, 6.0, True, "ghcr.io/team/bert:1", token)


@pytest.fixture
def env(monkeypatch):
    for k, v in {"AWS_ACCESS_KEY_ID": "testing", "AWS_SECRET_ACCESS_KEY": "testing", "AWS_SESSION_TOKEN": "testing",
                 "AWS_DEFAULT_REGION": "us-east-1"}.items():
        monkeypatch.setenv(k, v)
    with mock_aws():
        boto3.client("s3", region_name="us-east-1").create_bucket(Bucket="gc-test")
        iam = boto3.client("iam", region_name="us-east-1")                  # the instance profile must exist, as in real AWS
        iam.create_role(RoleName="gc-instance", AssumeRolePolicyDocument="{}")
        iam.create_instance_profile(InstanceProfileName="gc-profile")
        iam.add_role_to_instance_profile(InstanceProfileName="gc-profile", RoleName="gc-instance")
        ami = boto3.client("ec2", region_name=REGION).describe_images()["Images"][0]["ImageId"]
        boto3.client("ssm", region_name=REGION).put_parameter(Name="/test/ami", Value=ami, Type="String")
        clock = Clock()
        cfg = AwsConfig(bucket="gc-test", instance_profile="gc-profile", ami_ssm_param="/test/ami", regions=[REGION])
        yield AwsProvider(cfg, clock=clock), clock, boto3.client("s3", region_name="us-east-1")


def put(s3, key, body):
    s3.put_object(Bucket="gc-test", Key=key, Body=body)


def test_launch_returns_a_handle_and_tags_the_instance(env):
    aws, clock, _ = env
    handle = aws.launch(req())
    region, iid = handle.split(":")
    assert region == REGION and iid.startswith("i-")
    inst = boto3.client("ec2", region_name=REGION).describe_instances(InstanceIds=[iid])["Reservations"][0]["Instances"][0]
    tags = {t["Key"]: t["Value"] for t in inst["Tags"]}
    assert tags["greencloud:managed"] == "true" and tags["greencloud:run-id"] == "7"
    assert aws.describe(handle).state == "running"


def test_spot_launch_requests_spot_capacity(env):
    aws, _, _ = env
    handle = aws.launch(req("Spot"))
    inst = boto3.client("ec2", region_name=REGION).describe_instances(
        InstanceIds=[handle.split(":")[1]])["Reservations"][0]["Instances"][0]
    assert inst.get("InstanceLifecycle") == "spot"


def test_list_running_finds_only_our_tagged_instances(env):
    aws, _, _ = env
    mine = aws.launch(req())
    boto3.client("ec2", region_name=REGION).run_instances(ImageId=aws._ami(REGION, "t3.large"), MinCount=1, MaxCount=1)
    assert [(h, rid) for h, rid, _ in aws.list_running()] == [(mine, 7)]


def test_job_exit_codes_become_finished_or_failed(env):
    aws, _, s3 = env
    handle = aws.launch(req())
    iid = handle.split(":")[1]
    put(s3, f"instances/{iid}/exit_code", "0\n")
    assert aws.describe(handle).state == "finished"
    put(s3, f"instances/{iid}/exit_code", "1\n")
    assert aws.describe(handle).state == "failed"


def test_terminate_is_reported_and_is_safe_to_repeat(env):
    aws, _, _ = env
    handle = aws.launch(req())
    aws.terminate(handle)
    aws.terminate(handle)
    assert aws.describe(handle).state == "terminated"
    assert aws.list_running() == []


def test_heartbeat_notice_and_checkpoint_come_from_s3(env):
    aws, _, s3 = env
    handle = aws.launch(req())
    iid = handle.split(":")[1]
    assert aws.heartbeat(handle) is None and aws.notice(handle) is False and aws.latest_checkpoint(7) is None
    put(s3, f"instances/{iid}/heartbeat", "now")
    put(s3, f"instances/{iid}/notice", "now")
    put(s3, "runs/7/progress.json", '{"progress": 0.42}')
    assert isinstance(aws.heartbeat(handle), datetime) and aws.notice(handle) is True
    assert aws.latest_checkpoint(7) == pytest.approx(0.42)


def test_bad_or_out_of_range_progress_is_handled(env):
    aws, _, s3 = env
    put(s3, "runs/7/progress.json", "not json")
    assert aws.latest_checkpoint(7) is None
    put(s3, "runs/7/progress.json", '{"progress": 7}')
    assert aws.latest_checkpoint(7) == 1.0


def test_a_just_launched_instance_that_ec2_cannot_see_yet_counts_as_running(env):
    aws, clock, _ = env
    ghost = f"{REGION}:i-0123456789abcdef0"
    aws._recent[ghost] = clock.now
    assert aws.describe(ghost).state == "running"
    clock.now += timedelta(minutes=5)
    assert aws.describe(ghost).state == "missing"


def test_gpu_instances_need_a_configured_image(env):
    aws, _, _ = env
    with pytest.raises(CapacityError, match="GPU image"):
        aws.launch(req(itype="g5.xlarge"))


def test_capacity_errors_become_capacity_errors_and_others_stay_loud(env):
    aws, _, _ = env

    class Boom:
        def __init__(self, code):
            self.code = code

        def run_instances(self, **kw):
            raise ClientError({"Error": {"Code": self.code, "Message": "nope"}}, "RunInstances")

    aws._clients[("ec2", REGION)] = Boom("InsufficientInstanceCapacity")
    with pytest.raises(CapacityError):
        aws.launch(req())
    aws._clients[("ec2", REGION)] = Boom("UnauthorizedOperation")
    with pytest.raises(AwsConnectionError):
        aws.launch(req())


def test_assume_role_credentials_are_cached_and_refreshed(env):
    _, clock, _ = env
    cfg = AwsConfig(bucket="gc-test", instance_profile="p", role_arn="arn:aws:iam::123456789012:role/GreenCloudAccess",
                    external_id="ext-12345678", regions=[REGION])
    aws = AwsProvider(cfg, clock=utcnow)
    first = aws._session()
    assert aws._session() is first                                  # reused while valid
    aws._expiry = utcnow() + timedelta(minutes=2)          # about to expire
    assert aws._session() is not first                              # refreshed


def test_check_connection_reports_a_missing_bucket(env):
    cfg = AwsConfig(bucket="no-such-bucket", instance_profile="p", regions=[REGION])
    with pytest.raises(AwsConnectionError):
        check_connection(cfg)
    check_connection(AwsConfig(bucket="gc-test", instance_profile="p", regions=[REGION]))


# ---- pure classification (no AWS needed) ----
def inst(state, code="", reason=""):
    return {"State": {"Name": state}, "StateReason": {"Code": code}, "StateTransitionReason": reason}


def test_classify_covers_every_ending():
    assert classify(inst("running"), None).state == "running"
    assert classify(inst("pending"), None).state == "running"
    assert classify(None, None).state == "missing"
    i = classify(inst("terminated", "Server.SpotInstanceTermination", "Server.SpotInstanceTermination: (2026-10-26 12:30:05 GMT)"), None)
    assert i.state == "interrupted" and i.ended_at == datetime(2026, 10, 26, 12, 30, 5)
    assert classify(inst("terminated", "Client.UserInitiatedShutdown"), None).state == "terminated"
    assert classify(inst("running"), 0).state == "finished"         # the job's own result beats the instance state
    assert classify(inst("terminated", "Client.UserInitiatedShutdown"), 2).state == "failed"
```


**Append** this block to the end of your existing **`tests/test_api.py`**:


```python
# ---- chunk 8: AWS wiring ----
def test_unsafe_image_names_are_rejected(client):
    r = client.post("/workloads", json=job(image="x; rm -rf /"), headers=signup(client))
    assert r.status_code == 422 and "image" in r.json()["fields"]


def test_monitor_endpoint_checks_runs(client):
    h = signup(client)
    w = submit(client, h)
    client.post(f"/workloads/{w['id']}/approve", headers=h)
    assert client.post("/admin/monitor", headers=h).json() == {"runs_checked": 1}


def test_dev_endpoints_disappear_when_using_real_aws(client, monkeypatch):
    from app.config import settings
    h = signup(client)
    monkeypatch.setattr(settings, "cloud_provider", "aws")
    r = client.post("/dev/advance", json={"hours": 1}, headers=h)
    assert r.status_code == 404 and r.json()["code"] == "not_found"


def test_real_aws_must_be_configured_before_approving(client, monkeypatch):
    from app.config import settings
    h = signup(client)
    w = submit(client, h)
    monkeypatch.setattr(settings, "cloud_provider", "aws")
    monkeypatch.setattr(settings, "aws_bucket", "")
    r = client.post(f"/workloads/{w['id']}/approve", headers=h)
    assert r.status_code == 503 and r.json()["code"] == "aws_not_configured"


def test_aws_role_check_is_real_when_using_aws(client, monkeypatch):
    from app.api.routers import admin as admin_router
    from app.config import settings
    from app.execution.aws_provider import AwsConnectionError
    h = signup(client)
    monkeypatch.setattr(settings, "cloud_provider", "aws")
    monkeypatch.setattr(settings, "aws_bucket", "gc-test")
    arn = "arn:aws:iam::123456789012:role/GreenCloudAccess"

    def refuse(cfg):
        raise AwsConnectionError("Could not assume the AWS role.")

    monkeypatch.setattr(admin_router, "check_connection", refuse)
    r = client.post("/settings/aws/verify", json={"role_arn": arn}, headers=h)
    assert r.status_code == 422 and r.json()["code"] == "aws_unreachable"
    monkeypatch.setattr(admin_router, "check_connection", lambda cfg: None)
    assert client.post("/settings/aws/verify", json={"role_arn": arn}, headers=h).json()["aws_connected"] is True


def test_get_cloud_builds_one_provider_per_role(monkeypatch):
    from app.api import deps
    from app.config import settings
    from app.execution.aws_provider import AwsProvider
    monkeypatch.setattr(settings, "cloud_provider", "aws")
    monkeypatch.setattr(settings, "aws_bucket", "gc-test")
    monkeypatch.setattr(settings, "aws_instance_profile", "gc-profile")
    deps._aws.clear()
    a, b = deps.get_cloud(), deps.get_cloud()
    assert isinstance(a, AwsProvider) and a is b
    deps._aws.clear()
```

Run everything:


```powershell
pytest
```

**Check:** **`93 passed`** with moto installed (it takes about 35 seconds, because of the mock AWS), or `80 passed, 1 skipped` without it. If a number is lower, read the first error, which names the file and line.

---

## 8. Step 6: Configure `.env`

Add these to `backend/.env` (and the same names with placeholders to `.env.example`). Use your real values from Step 3's outputs:


```text
CLOUD_PROVIDER=aws
AWS_BUCKET=greencloud-123456789012-us-east-1
AWS_BUCKET_REGION=us-east-1
AWS_INSTANCE_PROFILE=greencloud-InstanceProfile-XXXXXXXX
AWS_ROLE_ARN=arn:aws:iam::123456789012:role/GreenCloudAccess
AWS_EXTERNAL_ID=gc-ext-your-value
```

`CLOUD_PROVIDER=aws` is what switches the API from the simulated cloud to real AWS. To go back to the simulation at any time, set it back to `fake`.

The platform uses the credentials from `aws configure` (the `greencloud-collector` user) to assume the role. If you use a named profile, also set `AWS_PROFILE`.

**Check:** `python -c "from app.config import settings; print(settings.cloud_provider, settings.aws_bucket)"` prints `aws` and your bucket name.

---

## 9. Step 7: Smoke test, one instance and nothing else

**What and why.** Before involving the whole platform, prove that the provider can launch one small instance, see it run, see it finish, and terminate it. The script always terminates the instance when it ends, times out, or you press `Ctrl+C`.


```powershell
python -m app.execution.aws_smoke --region us-east-1
```

It launches an on-demand `t3.small` running a tiny public image that exits immediately. Expected output looks like this (timings will differ):


```text
Launching On-demand t3.small in us-east-1 ...
Launched: us-east-1:i-0abc123def4567890
      0s  running, no heartbeat yet
     75s  running, last heartbeat 14:02:31 UTC
    105s  finished
Result: finished
Terminated us-east-1:i-0abc123def4567890 (always done, so nothing keeps billing)
Still running: none
```

It takes about two minutes, mostly the instance booting and installing Docker. Then try Spot, which is what the platform normally uses:


```powershell
python -m app.execution.aws_smoke --region us-east-1 --purchase Spot
```

**Check:** both runs end with `Result: finished` and `Still running: none`. In the EC2 console, the instance shows as terminated.

If it does not work, see Troubleshooting. The most common causes are the role trust (External ID), a missing default VPC, or a quota.

---

## 10. Step 8: A full run through your API

**What and why.** Now use the whole platform with real AWS: plan, approve, run, monitor, finish.

1. Start the API: `uvicorn app.main:app --reload` (with `CLOUD_PROVIDER=aws`).
2. In Postman or `/docs`: register or log in, and keep the token.
3. **Restrict regions for now.** Send `PUT /settings` with `{"budget": 20, "default_mode": "Balanced", "regions": ["us-east-1"]}`, using the region where you verified the default VPC. This keeps the first runs in one place and caps spending at $20.
4. Submit a small CPU workload with `POST /workloads`:


```json
{
  "name": "aws smoke job",
  "image": "public.ecr.aws/docker/library/busybox:latest",
  "workload_type": "Batch / ETL",
  "duration_h": 1,
  "deadline": "2026-12-01T18:00:00Z",
  "mode": "Cost",
  "min_vcpu": 1,
  "min_memory_gb": 1,
  "min_gpus": 0
}
```

5. `POST /workloads/{id}/approve`. The response shows the first attempt, with an `instance_id` like `us-east-1:i-0abc...` and its purchase type.
6. Call `POST /admin/monitor` every 30 to 60 seconds and `GET /workloads/{id}`. After one to three minutes the status becomes `Completed`.

**Check:** the workload ends `Completed`, `actual_cost` is a small number, and the EC2 console shows the instance terminated. Then, from CloudShell, confirm nothing is left running:


```powershell
aws ec2 describe-instances --region us-east-1 --filters "Name=tag:greencloud:managed,Values=true" "Name=instance-state-name,Values=pending,running" --query "Reservations[].Instances[].InstanceId"
```

The list should be empty.

---

## 11. Step 9: A job that checkpoints, and a real recovery

**What and why.** This is the part that proves the whole point of chunk 5 on real AWS: a job is interrupted, and the platform resumes it from its last checkpoint on a new instance. You need a job that follows the checkpoint contract (`docs/checkpoint_contract.md`). This small demo job does 60 steps of 10 seconds, saves its progress to S3 after every step, saves again when it receives SIGTERM, and resumes from `GC_START_PROGRESS`.

Create a folder `demo_job/` with these two files:


**`demo_job/job.sh`**

```bash
#!/bin/sh
# A tiny checkpointing job for testing GreenCloud AI. It "works" for 60 steps of 10 seconds (10 minutes),
# saves its progress to S3 after every step, and resumes from the saved progress if it is restarted.
# It follows the checkpoint contract: GC_CHECKPOINT_URI and GC_START_PROGRESS come from the platform.
TOTAL=60
STEP_SECONDS=${STEP_SECONDS:-10}
CHECKPOINT="${GC_CHECKPOINT_URI}progress.json"

# the start step from GC_START_PROGRESS (a decimal such as 0.2500), using plain shell arithmetic only
P="${GC_START_PROGRESS:-0}"
INT="${P%%.*}"
FRAC="${P#*.}"
if [ "$FRAC" = "$P" ]; then FRAC=0; fi
FRAC="${FRAC}000"
FRAC3="${FRAC%"${FRAC#???}"}"
START_MILLI=$(( INT * 1000 + 1${FRAC3} - 1000 ))
STEP=$(( START_MILLI * TOTAL / 1000 ))

save() {
  PCT=$(printf '%d.%03d' $(( STEP / TOTAL )) $(( STEP * 1000 / TOTAL % 1000 )))
  echo "{\"progress\": ${PCT}}" | aws s3 cp - "${CHECKPOINT}" --only-show-errors
  echo "saved progress ${PCT} (step ${STEP} of ${TOTAL})"
}

on_term() { echo "SIGTERM received: saving a final checkpoint"; save; exit 143; }
trap on_term TERM INT

echo "run ${GC_RUN_ID} attempt ${GC_ATTEMPT}: starting at step ${STEP} of ${TOTAL}"
while [ "$STEP" -lt "$TOTAL" ]; do
  sleep "$STEP_SECONDS" &
  wait $!
  STEP=$(( STEP + 1 ))
  save
done
echo "done"
```


**`demo_job/Dockerfile`**

```dockerfile
# Official AWS CLI image (public). It already contains the `aws` command the job uses to save checkpoints.
FROM public.ecr.aws/aws-cli/aws-cli:latest
COPY job.sh /job.sh
ENTRYPOINT ["/bin/sh", "/job.sh"]
```


Build and publish the image. Docker Hub is simplest: create a free account and a public repository, then (replace `yourname`):


```powershell
cd demo_job
docker build -t yourname/gc-demo-job:1 .
docker login
docker push yourname/gc-demo-job:1
```

(The image uses the public AWS CLI image as its base. If your build fails there, check that image's current name in the AWS documentation. The demo job's shell logic was tested locally, but the image itself was not built here.)

Now run it:

1. Submit a workload with `"image": "yourname/gc-demo-job:1"`, `"duration_h": 1`, `"mode": "Cost"`, `"min_vcpu": 1`, `"min_memory_gb": 1`, `"min_gpus": 0`, and approve it.
2. Call `POST /admin/monitor` every minute. After the instance boots (1 to 3 minutes), `GET /workloads/{id}` shows `run.progress` rising as the job saves checkpoints.
3. When progress is around 0.2 to 0.5, **terminate the instance yourself** in the EC2 console (select it, then Instance state, then Terminate). This simulates the instance being lost.
4. Keep calling `POST /admin/monitor`. The attempt ends as `interrupted`, a **second attempt** launches (possibly in another region if you did not restrict regions), and its `start_progress` equals the last saved checkpoint, not zero.
5. When the job finishes, the status is `Recovered`, and `GET /workloads/{id}` shows two attempts, the cost of each, and `wasted_h`.

**Check:** the second attempt resumed from a non-zero progress. That is the recovery working on real AWS.

**A real Spot interruption.** Terminating by hand is a good first test, but it is not identical to AWS reclaiming Spot capacity (the state reason differs, and no warning is sent). AWS offers a Fault Injection Service that can send a genuine Spot interruption warning to your instance. Look up its current documentation, check its small cost, and try it once your manual test works. When you do, confirm in the EC2 console that the terminated instance's state reason starts with `Server.SpotInstance`, because the provider relies on that text to classify interruptions.

---

## 12. Step 10: Background monitoring

**What and why.** `POST /admin/monitor` is a manual check. In normal use, a background task checks all active runs every minute and removes any instance that belongs to no active run (the reaper, which protects you from paying for orphans).

In `app/celery_app.py`, add `"app.execution.tasks"` to the `include` list, and add these two entries to `beat_schedule`:


```python
    "monitor": {"task": "app.execution.tasks.monitor_runs", "schedule": 60.0},
    "reaper": {"task": "app.execution.tasks.reap_orphans", "schedule": 600.0},
```

Start the worker and the scheduler in two terminals (inside `backend/`, with the virtual environment active). On Windows the worker needs `--pool=solo`:


```powershell
celery -A app.celery_app worker --loglevel=info --pool=solo
celery -A app.celery_app beat --loglevel=info
```

**Check:** the worker log shows `monitor_runs` succeeding every minute. With `CLOUD_PROVIDER=fake` the tasks do nothing on purpose, because the simulated cloud only exists inside the API process.

---

## 13. Step 11: Connecting a customer's AWS account

Everything above used one account for both the platform and the "customer". The product design (Settings, then Connect AWS) is for other people's accounts, and the code already supports it:

1. The customer runs the same CloudFormation template in their own account, passing **your** platform account ID and the **External ID shown to them** by `GET /settings` (`aws_external_id`).
2. They paste the `RoleArn` output into Settings. `POST /settings/aws/verify` now makes a real check: it assumes the role and reaches S3 and EC2. A wrong ID, a missing permission or a missing bucket returns a clear message.
3. From then on, that organization's workloads run in the customer's account through their role, because `get_cloud` prefers a connected organization's own role.

One limit: the bucket and instance profile names still come from your `.env`, so this version assumes they use the names your template creates. Per-organization bucket settings are a natural next improvement.

---

## 14. Step 12: Clean up

When you have finished testing, remove what you created:


```powershell
aws ec2 describe-instances --region us-east-1 --filters "Name=tag:greencloud:managed,Values=true" "Name=instance-state-name,Values=pending,running" --query "Reservations[].Instances[].InstanceId"
aws s3 rm s3://YOUR-BUCKET-NAME --recursive
aws cloudformation delete-stack --stack-name greencloud --region us-east-1
```

The first command should print an empty list (terminate anything it lists). The bucket must be emptied before the stack can delete it. If you do not want to keep testing, also set `CLOUD_PROVIDER=fake` in `.env`, and keep your budget alert.

Commit your work:


```powershell
git add .
git commit -m "chunk 8: real AWS provider, startup script, monitoring, infrastructure template"
```


---

## 15. Troubleshooting

| Symptom | Likely cause and fix |
| --- | --- |
| `Could not assume the AWS role` | Step 2's `sts:AssumeRole` policy is missing, or `AWS_EXTERNAL_ID` or the account ID in the stack does not match |
| `UnauthorizedOperation` on launch | A permission is missing in the access role. The error includes an encoded message: decode it with `aws sts decode-authorization-message --encoded-message <text>` (run with admin rights) and it names the exact missing action. Add it to the template and redeploy |
| `VcpuLimitExceeded` or `MaxSpotInstanceCountExceeded` | Your quota is too low. The run falls back to other options. Request a quota increase in Service Quotas |
| `InsufficientInstanceCapacity` | Normal. The platform tries the next option and then on-demand |
| `No GPU image is configured` | GPU instance types need `AWS_GPU_AMI_SSM_PARAM` set to the public parameter name of a GPU-ready image (look up the current name in the AWS documentation and test it with `aws ssm get-parameter --name <name>`), and a GPU quota |
| `AWS refused to launch ... VPCIdNotSpecified` | The region has no default VPC. Create one (Step 1) or restrict regions |
| `AWS refused to launch ... InvalidParameterValue` about the instance profile | `AWS_INSTANCE_PROFILE` is wrong. Copy the `InstanceProfileName` output exactly |
| Instance runs but there is never a heartbeat | The startup script failed. Read it with `aws ec2 get-console-output --instance-id i-... --region ...` (works while the instance exists). Typical causes: no internet route, or the bucket name or region is wrong |
| Run fails with a non-zero exit code quickly | Often exit code 125 or 1: the image could not be pulled (name typo, private image) or the container crashed. The console output shows Docker's error |
| `NoSuchBucket` or `AccessDenied` on S3 | `AWS_BUCKET` or `AWS_BUCKET_REGION` is wrong, or the role cannot reach it |
| A run seems stuck in `Running` | Call `POST /admin/monitor` (or start the background tasks). The status only changes when the monitor checks |
| Run marked `Recovering` for a long time | No capacity or a config problem on every option. After six checks it fails with a message. Check regions, quotas and the default VPC |
| Tests: `1 skipped` | `moto` is not installed, so the AWS provider test file is skipped. `pip install "moto[ec2,s3,sts,iam,ssm]"` |

---

## 16. Limits, security notes and what comes next

**Security design**

- The platform holds no long-lived customer credentials. It assumes a role for up to an hour and refreshes before expiry.
- The External ID prevents the "confused deputy" problem, where one customer's role could be tricked into serving another.
- The access role can only launch instances tagged by the platform, and only stop instances carrying that tag.
- Instances use IMDSv2 only, have no inbound access, and their role can only reach the checkpoint bucket and pull images.
- Image names are validated and shell-quoted so they cannot inject commands into the startup script.

**Known limits**

- Not tested against real AWS yet. The IAM policy in particular is only syntax-checked. Use the decode tip above if a permission is missing.
- The `Server.SpotInstance...` state reason used to recognize interruptions is based on AWS's documented behavior and mock tests. Confirm it on your first real interruption.
- Instances launch into each region's default VPC with a public address, and install Docker at boot. Boot adds 1 to 3 minutes per attempt, which is more than the 6-minute restart allowance in `RESTART_OVERHEAD_H` if you are unlucky. Raise it if your jobs have tight deadlines.
- GPU jobs need a GPU image parameter and quota, and the GPU path has had no testing at all.
- Disk size is fixed at 30 GB by default (`root_volume_gb`).
- Only x86 instance types are supported.
- Heartbeats and exit codes depend on the startup script. A job that ignores the checkpoint contract still runs, but cannot resume.
- Data transfer between regions (a job's data in one place, the instance in another) is not modeled in plan costs.

**What comes next (optional)**

- Terraform instead of CloudFormation, if your report calls for it.
- GitHub Actions to run the tests on every push.
- CloudWatch alarms and a Grafana dashboard for the monitor and the reaper.
- Per-organization bucket and profile settings.
- ML forecasting (chunk 9), now that real runs give you real data about costs and interruptions.
