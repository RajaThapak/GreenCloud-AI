# app/config.py
from pydantic import model_validator
from pydantic_settings import BaseSettings

class Settings(BaseSettings):
    database_url: str 
    redis_url: str 
    ELECTRICITYMAPS_TOKEN: str = ""
    electricitymaps_base_url: str = "https://api.electricitymaps.com/v4"
    auth_secret: str = ""
    auth_token_ttl_minutes: int = 60
    jwt_secret: str = "change-me-in-env"
    jwt_expire_minutes: int = 480
    cors_origins: str = "http://localhost:5173"
    cloud_provider: str = "fake"
    aws_bucket: str = ""
    aws_bucket_region: str = "us-east-1"
    aws_instance_profile: str = ""
    aws_role_arn: str = ""
    aws_external_id: str = ""
    aws_access_key_id: str = ""
    aws_secret_access_key: str = ""
    aws_session_token: str = ""
    aws_profile: str = ""
    aws_gpu_ami_ssm_param: str = ""
    market_data_collection_enabled: bool = False
    class Config:
        env_file = ".env"

    @model_validator(mode="after")
    def validate_auth_configuration(self):
        if (
            not self.auth_secret
            or self.auth_secret == "change-this-auth-secret-in-production"
            or len(self.auth_secret) < 32
        ):
            raise ValueError(
                "AUTH_SECRET must be configured with at least 32 non-placeholder characters."
            )
        if self.auth_token_ttl_minutes <= 0:
            raise ValueError("AUTH_TOKEN_TTL_MINUTES must be greater than zero.")
        if self.cloud_provider not in {"fake", "aws"}:
            raise ValueError("CLOUD_PROVIDER must be either 'fake' or 'aws'.")
        return self

settings = Settings()