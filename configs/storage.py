from enum import StrEnum
from typing import Optional
from pydantic_settings import BaseSettings, SettingsConfigDict


class StorageProvider(StrEnum):
    AWS_S3 = "aws_s3"
    S3 = "s3"
    GCS = "gcs"
    LOCAL = "local"
    MEMORY = "memory"


class StorageSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_prefix="STORAGE_",
        extra="ignore",
    )

    # Active storage provider selection (e.g. "aws_s3", "gcs", "local", "memory")
    provider: StorageProvider = StorageProvider.LOCAL

    # Default bucket or container name
    default_bucket: str = "adaba-assets"
    # Route evidence separately when an evidence vault is configured.
    evidence_bucket: str | None = None

    # Base public URL / CDN domain (e.g. "https://cdn.adaba.ai" or "https://storage.googleapis.com/adaba-assets")
    public_url_base: Optional[str] = None

    # Presigned / signed URL default expiration time in seconds (default: 1 hour)
    signed_url_expiration_seconds: int = 3600

    # --------------------------------------------------------------------------
    # AWS S3 / S3-Compatible Storage Configuration (MinIO, Cloudflare R2, etc.)
    # --------------------------------------------------------------------------
    s3_access_key_id: Optional[str] = None
    s3_secret_access_key: Optional[str] = None
    s3_region: str = "us-east-1"
    s3_endpoint_url: Optional[str] = None  # e.g. "http://localhost:9000" for MinIO or "https://<account_id>.r2.cloudflarestorage.com"
    s3_session_token: Optional[str] = None

    # --------------------------------------------------------------------------
    # Google Cloud Storage (GCS) Configuration
    # --------------------------------------------------------------------------
    gcs_project_id: Optional[str] = None
    gcs_credentials_file: Optional[str] = None  # Path to service account JSON file
    gcs_credentials_json: Optional[str] = None  # Raw JSON string of service account key
    gcs_bucket_location: str = "US"

    # --------------------------------------------------------------------------
    # Local Filesystem Storage Configuration
    # --------------------------------------------------------------------------
    local_storage_dir: str = "./storage/blobs"
    local_base_url: str = "http://localhost:8000/media"


storage_settings = StorageSettings()
