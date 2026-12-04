
from app.scheduler.ec2_execution_service import EC2ExecutionService


def main():
    service = EC2ExecutionService()
    instance_id = None

    print("========== GREENCloud AI EXECUTION TEST ==========")

    try:
        # 1. Launch one real EC2 instance
        print("\n[1] Launching EC2 instance...")

        result = service.launch_instance(dry_run=False)

        instance_id = result["instance_id"]

        print("Launch successful!")
        print("Instance ID:", instance_id)

        # 2. Wait until instance becomes running
        print("\n[2] Waiting for instance to start...")

        service.ec2.get_waiter("instance_running").wait(
            InstanceIds=[instance_id],
            WaiterConfig={
                "Delay": 10,
                "MaxAttempts": 30
            }
        )

        # 3. Verify instance status
        status = service.get_instance_status(instance_id)

        print("\n[3] Instance status:")
        print(status)

    except Exception as error:
        print("\nExecution error:", error)

    finally:
        # 4. Always attempt cleanup if launch succeeded
        if instance_id:
            print("\n[4] Cleaning up EC2 instance...")

            try:
                current = service.get_instance_status(instance_id)

                if current["state"] not in ["terminated", "shutting-down"]:
                    service.terminate_instance(instance_id)

                # 5. Wait for termination confirmation
                service.ec2.get_waiter("instance_terminated").wait(
                    InstanceIds=[instance_id],
                    WaiterConfig={
                        "Delay": 10,
                        "MaxAttempts": 30
                    }
                )

                print("Instance successfully terminated!")
                print("Instance ID:", instance_id)

            except Exception as cleanup_error:
                print("CLEANUP NEEDS ATTENTION:", cleanup_error)
                print("Check this instance in AWS EC2 Console.")

    print("\n========== TEST FINISHED ==========")


if __name__ == "__main__":
    main()
