from uuid import UUID
from sqlalchemy import JSON, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column
from includes.models import AbstractBaseModel, fk_column

class FrameworkReview(AbstractBaseModel):
    __tablename__='case_framework_review'
    __table_args__=(UniqueConstraint('case_id','version'),)
    case_id: Mapped[UUID]=fk_column('case.id',ondelete='CASCADE')
    reviewer_id: Mapped[UUID | None]=fk_column('user.id',nullable=True,ondelete='SET NULL')
    version: Mapped[int]=mapped_column(nullable=False)
    policy_version: Mapped[str]=mapped_column(String(80),nullable=False)
    snapshot_digest: Mapped[str]=mapped_column(String(64),nullable=False)
    findings: Mapped[dict]=mapped_column(JSON,nullable=False)
    result: Mapped[dict]=mapped_column(JSON,nullable=False)
