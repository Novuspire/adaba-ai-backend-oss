from uuid import UUID
from sqlalchemy import JSON
from sqlalchemy.orm import Mapped, mapped_column
from includes.models import AbstractBaseModel, fk_column


class WorkspacePreference(AbstractBaseModel):
    __tablename__ = 'workspace_preference'
    user_id: Mapped[UUID] = fk_column('user.id', unique=True)
    notifications: Mapped[dict] = mapped_column(JSON, default=lambda: {'cases': True, 'messages': True, 'feedback': True}, nullable=False)
    read_events: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
