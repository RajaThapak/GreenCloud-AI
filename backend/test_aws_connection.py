
import boto3
from botocore.exceptions import ClientError

def test_aws_connection():
    try:
        session = boto3.Session(
            region_name="ap-south-1"
        )

        sts = session.client("sts")
        identity = sts.get_caller_identity()

        ec2 = session.client("ec2")
        response = ec2.describe_regions(
            AllRegions=False
        )

        print("AWS connection successful!")
        print("Account:", identity["Account"])
        print("IAM ARN:", identity["Arn"])
        print("Configured region:", session.region_name)
        print("Available regions:", len(response["Regions"]))

    except ClientError as error:
        print("AWS permission error:", error)

    except Exception as error:
        print("Connection error:", error)


if __name__ == "__main__":
    test_aws_connection()
