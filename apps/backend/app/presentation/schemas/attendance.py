"""Attendance transport schemas."""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel

from app.domain.shared.enums import EventDirection
from app.presentation.schemas.common import PaginatedResponse


class AttendanceEventItemResponse(BaseModel):
    id: UUID
    person_id: UUID
    person_full_name: str
    snapshot_media_asset_id: UUID | None
    recognized_at: datetime
    event_direction: EventDirection
    match_score: float | None
    spoof_score: float | None
    event_source: str
    is_valid: bool


class AttendanceEventListResponse(PaginatedResponse):
    items: list[AttendanceEventItemResponse]


class AttendanceDailySummaryResponse(BaseModel):
    work_date: date
    total_events: int
    unique_persons: int
    total_entries: int
    total_exits: int
    unknown_count: int
    spoof_alert_count: int


class AttendanceHourlyStatItemResponse(BaseModel):
    hour: str
    events: int
    entries: int
    exits: int
    alerts: int


class AttendanceHourlyStatsResponse(BaseModel):
    work_date: date
    items: list[AttendanceHourlyStatItemResponse]


AttendancePresenceStatus = Literal["present", "late", "absent"]


class AttendancePresenceDayItemResponse(BaseModel):
    person_id: UUID
    work_date: date
    first_event: AttendanceEventItemResponse | None
    last_event: AttendanceEventItemResponse | None
    first_seen_at: datetime | None
    last_seen_at: datetime | None
    recognition_count: int
    status: AttendancePresenceStatus


class AttendanceDailyPresenceResponse(BaseModel):
    work_date: date
    items: list[AttendancePresenceDayItemResponse]


class AttendancePresenceReportItemResponse(BaseModel):
    person_id: UUID
    present_days: int
    late_days: int
    absent_days: int
    total_recognitions: int


class AttendancePresenceReportResponse(BaseModel):
    from_date: date
    to_date: date
    items: list[AttendancePresenceReportItemResponse]


class AttendancePersonPresenceReportResponse(BaseModel):
    person_id: UUID
    from_date: date
    to_date: date
    items: list[AttendancePresenceDayItemResponse]
