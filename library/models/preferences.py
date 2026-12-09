from sqlalchemy import String
from sqlalchemy.orm import Mapped, mapped_column

from includes.models import Base


class LibraryPreferences(Base):
    __tablename__ = "library_preferences"

    organization_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    default_jurisdiction: Mapped[str | None] = mapped_column(String(100))
