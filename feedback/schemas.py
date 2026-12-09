from datetime import datetime
from typing import Literal
from uuid import UUID
from pydantic import BaseModel

Category = Literal['bug', 'experience', 'ai_response', 'suggestion', 'other']
Status = Literal['new', 'in_progress', 'awaiting_clarification', 'resolved', 'closed']
Dashboard = Literal['survivor', 'lawyer', 'organisation']


class TicketSummary(BaseModel):
    id: UUID
    reference: str
    title: str
    category: Category
    dashboard: Dashboard
    status: Status
    created_at: datetime
    updated_at: datetime
    assignee_id: UUID | None


class ScreenshotSummary(BaseModel):
    id: UUID
    filename: str
    size_bytes: int


class EntrySummary(BaseModel):
    id: UUID
    body: str
    internal: bool
    kind: str
    author_label: str
    created_at: datetime


class TicketDetail(TicketSummary):
    description: str
    page_path: str
    app_version: str
    reporter_label: str
    reporter_id: UUID
    assignee_label: str | None
    can_manage: bool
    screenshots: list[ScreenshotSummary]
    entries: list[EntrySummary]


class TicketPage(BaseModel):
    items: list[TicketSummary]
    total: int
    offset: int
    limit: int


class FeedbackCapabilities(BaseModel):
    can_manage: bool
    max_files: int
    max_file_bytes: int
    max_total_bytes: int


class FeedbackAssignee(BaseModel):
    id: UUID
    label: str
