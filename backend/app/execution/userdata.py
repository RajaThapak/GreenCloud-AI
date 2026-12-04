"""Safe EC2 startup script for running a workload and publishing markers to S3."""
from __future__ import annotations

import shlex


TEMPLATE = r"""#!/bin/bash
set -u
RUN_ID=@@RUN_ID@@
ATTEMPT=@@ATTEMPT@@
BUCKET=@@BUCKET@@
BUCKET_REGION=@@BUCKET_REGION@@
IMAGE=@@IMAGE@@
START_PROGRESS=@@START_PROGRESS@@
GPU_FLAG=@@GPU_FLAG@@
AWS="aws --region ${BUCKET_REGION} --only-show-errors"
TOKEN=$(curl -s -X PUT http://169.254.169.254/latest/api/token -H "X-aws-ec2-metadata-token-ttl-seconds: 600")
IID=$(curl -s -H "X-aws-ec2-metadata-token: ${TOKEN}" http://169.254.169.254/latest/meta-data/instance-id)
RUN_URI="s3://${BUCKET}/runs/${RUN_ID}"
INST_URI="s3://${BUCKET}/instances/${IID}"
dnf install -y docker >/dev/null 2>&1
systemctl start docker
(
  while true; do
    date -u +%FT%TZ | ${AWS} s3 cp - "${INST_URI}/heartbeat"
    if curl -sf -H "X-aws-ec2-metadata-token: ${TOKEN}" http://169.254.169.254/latest/meta-data/spot/instance-action >/dev/null; then
      touch /tmp/interrupted
      date -u +%FT%TZ | ${AWS} s3 cp - "${INST_URI}/notice"
      docker kill --signal=SIGTERM job >/dev/null 2>&1
    fi
    sleep 30
  done
) &
docker run --name job ${GPU_FLAG} -e GC_RUN_ID="${RUN_ID}" -e GC_ATTEMPT="${ATTEMPT}" \
  -e GC_CHECKPOINT_URI="${RUN_URI}/" -e GC_START_PROGRESS="${START_PROGRESS}" "${IMAGE}"
CODE=$?
printf '%s\n' "${CODE}" | ${AWS} s3 cp - "${INST_URI}/exit_code"
shutdown -h now
"""


def build_user_data(
    *, run_id: int, attempt: int, bucket: str, bucket_region: str,
    image: str, start_progress: float, gpu: bool = False,
) -> str:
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
