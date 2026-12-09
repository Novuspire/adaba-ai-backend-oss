from uuid import UUID
from sqlalchemy import String, Text, JSON
from sqlalchemy.orm import Mapped, mapped_column
from includes.models import AbstractBaseModel, fk_column

class SurvivorResource(AbstractBaseModel):
    __tablename__ = 'survivor_resource'
    organization_key: Mapped[str] = mapped_column(String(64), index=True)
    author_id: Mapped[UUID | None] = fk_column('user.id', nullable=True, ondelete='SET NULL')
    title: Mapped[str] = mapped_column(String(160))
    description: Mapped[str] = mapped_column(String(600))
    kind: Mapped[str] = mapped_column(String(20))
    status: Mapped[str] = mapped_column(String(20), default='draft')
    content: Mapped[str] = mapped_column(Text, default='')
    url: Mapped[str] = mapped_column(String(2000), default='')
    cover: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    document: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    version: Mapped[int] = mapped_column(default=1)
