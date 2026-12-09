from uuid import UUID
from sqlalchemy import JSON, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column
from includes.models import AbstractBaseModel, fk_column

class TimelineSuggestionRun(AbstractBaseModel):
    __tablename__ = 'case_timeline_suggestion'
    __table_args__ = (UniqueConstraint('case_id', 'input_digest'),)
    case_id: Mapped[UUID] = fk_column('case.id', ondelete='CASCADE')
    input_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default='processing')
    model_id: Mapped[str] = mapped_column(String(200), nullable=False)
    events: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    attempts: Mapped[int] = mapped_column(nullable=False, default=1)
