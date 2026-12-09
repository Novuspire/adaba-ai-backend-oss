from enum import StrEnum
from typing import Any, Optional

from sqlalchemy import BigInteger, Boolean, JSON, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from constants.models import TableNames
from includes.models import AbstractBaseModel


class StorageProvider(StrEnum):
    AWS_S3 = "aws_s3"
    GCS = "gcs"
    CLOUDINARY = "cloudinary"
    AZURE_BLOB = "azure_blob"
    CLOUDFLARE_R2 = "cloudflare_r2"
    LOCAL = "local"
    OTHER = "other"


class Asset(AbstractBaseModel):
    __tablename__ = TableNames.ASSET

    # Original file details
    original_filename: Mapped[str] = mapped_column(String(255), nullable=False)
    mime_type: Mapped[str] = mapped_column(String(127), nullable=False, index=True)
    size_bytes: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    checksum: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)

    # Storage provider & location
    provider: Mapped[str] = mapped_column(
        String(50),
        default=StorageProvider.AWS_S3,
        nullable=False,
        index=True,
    )
    bucket: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    storage_key: Mapped[str] = mapped_column(Text, nullable=False, index=True)
    url: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    # Access control
    is_public: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    # Provider-specific metadata (e.g. S3 ETag/version, Cloudinary public_id/transforms, media dimensions)
    storage_metadata: Mapped[dict[str, Any]] = mapped_column(
        JSON,
        default=dict,
        server_default="{}",
        nullable=False,
    )
