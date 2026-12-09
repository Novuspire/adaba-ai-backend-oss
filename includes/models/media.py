from typing import TYPE_CHECKING, Optional
from uuid import UUID

from sqlalchemy.orm import Mapped, declared_attr, relationship

from constants.models import TableNames
from includes.models.base import fk_column

if TYPE_CHECKING:
    from assets.models.assets import Asset


class HasMediaMixin:
    """Mixin adding `media_id` foreign key and `media` relationship referencing Asset."""

    @declared_attr
    def media_id(cls) -> Mapped[Optional[UUID]]:
        return fk_column(f"{TableNames.ASSET}.id", nullable=True, ondelete="SET NULL")

    @declared_attr
    def media(cls) -> Mapped[Optional["Asset"]]:
        return relationship("Asset")
