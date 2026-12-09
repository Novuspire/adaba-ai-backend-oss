"""Services package containing messaging, email, storage, and business integrations."""

from includes.services.messaging.email import get_email_service
from includes.services.storage import get_storage_service

__all__ = ["get_email_service", "get_storage_service"]
