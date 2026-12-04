
import boto3
from botocore.exceptions import ClientError

REGION = "ap-south-1"

def inspect_ec2():
    ec2 = boto3.client("ec2", region_name=REGION)

    try:
        print("\n========== EC2 INFRASTRUCTURE ==========")

        # 1. Find the default VPC
        vpcs = ec2.describe_vpcs(
            Filters=[{"Name": "isDefault", "Values": ["true"]}]
        )["Vpcs"]

        if not vpcs:
            print("\nNo default VPC found.")
            return

        vpc_id = vpcs[0]["VpcId"]
        print("\nDefault VPC:", vpc_id)

        # 2. Find available subnets
        subnets = ec2.describe_subnets(
            Filters=[
                {"Name": "vpc-id", "Values": [vpc_id]},
                {"Name": "state", "Values": ["available"]}
            ]
        )["Subnets"]

        print("\nAvailable subnets:")

        for subnet in subnets:
            print(
                "Subnet:", subnet["SubnetId"],
                "| AZ:", subnet["AvailabilityZone"],
                "| Available IPs:", subnet["AvailableIpAddressCount"]
            )

        # 3. Find the default security group
        groups = ec2.describe_security_groups(
            Filters=[
                {"Name": "vpc-id", "Values": [vpc_id]},
                {"Name": "group-name", "Values": ["default"]}
            ]
        )["SecurityGroups"]

        print("\nDefault Security Groups:")

        for group in groups:
            print(
                "Group ID:", group["GroupId"],
                "| Name:", group["GroupName"]
            )

        # 4. Find latest Ubuntu 24.04 x86_64 AMI
        images = ec2.describe_images(
            Owners=["099720109477"],
            Filters=[
                {
                    "Name": "name",
                    "Values": [
                        "ubuntu/images/hvm-ssd-gp3/ubuntu-noble-24.04-amd64-server-*"
                    ]
                },
                {"Name": "architecture", "Values": ["x86_64"]},
                {"Name": "state", "Values": ["available"]},
                {"Name": "virtualization-type", "Values": ["hvm"]}
            ]
        )["Images"]

        if images:
            latest = sorted(
                images,
                key=lambda image: image["CreationDate"],
                reverse=True
            )[0]

            print("\nLatest Ubuntu AMI:")
            print("AMI ID:", latest["ImageId"])
            print("Name:", latest["Name"])
            print("Creation Date:", latest["CreationDate"])
        else:
            print("\nNo matching Ubuntu AMI found.")

        # 5. List existing EC2 key pairs
        key_pairs = ec2.describe_key_pairs()["KeyPairs"]

        print("\nExisting Key Pairs:")

        if key_pairs:
            for key in key_pairs:
                print(key["KeyName"])
        else:
            print("No key pairs found.")

        print("\n========== INSPECTION COMPLETE ==========")

    except ClientError as error:
        print("\nAWS Error:", error)

if __name__ == "__main__":
    inspect_ec2()
