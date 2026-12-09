from sqlalchemy import String
from sqlalchemy.orm import Mapped, mapped_column

from includes.models import Base


class LibraryFileDetails(Base):
    __tablename__ = "library_file_details"

    organization_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    store_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    document_id: Mapped[str] = mapped_column(String(512), primary_key=True)
    display_title: Mapped[str | None] = mapped_column(String(200))
