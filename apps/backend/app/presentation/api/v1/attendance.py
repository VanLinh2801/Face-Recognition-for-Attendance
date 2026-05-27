"""Attendance API endpoints."""

from __future__ import annotations

from datetime import date, datetime, time, timezone
from uuid import UUID

from fastapi import APIRouter, Depends, Query

from app.application.use_cases.attendance import (
    GetAttendanceDailyPresenceUseCase,
    GetAttendanceDailySummaryUseCase,
    GetAttendanceEventUseCase,
    GetAttendanceHourlyStatsUseCase,
    GetAttendancePersonPresenceReportUseCase,
    GetAttendancePresenceReportUseCase,
    ListAttendanceEventsQuery,
    ListAttendanceEventsUseCase,
    ListPersonAttendanceHistoryQuery,
    ListPersonAttendanceHistoryUseCase,
)
from app.bootstrap.container import Container
from app.core.dependencies import (
    get_admin_user,
    get_container,
    get_get_attendance_daily_presence_use_case,
    get_get_attendance_daily_summary_use_case,
    get_get_attendance_event_use_case,
    get_get_attendance_hourly_stats_use_case,
    get_get_attendance_person_presence_report_use_case,
    get_get_attendance_presence_report_use_case,
    get_list_attendance_events_use_case,
    get_list_person_attendance_history_use_case,
)
from app.core.filter_policy import validate_attendance_filter_range
from app.presentation.schemas.attendance import (
    AttendanceDailySummaryResponse,
    AttendanceDailyPresenceResponse,
    AttendanceEventItemResponse,
    AttendanceEventListResponse,
    AttendanceHourlyStatsResponse,
    AttendancePersonPresenceReportResponse,
    AttendancePresenceReportResponse,
)

router = APIRouter(prefix="/attendance", tags=["attendance"], dependencies=[Depends(get_admin_user)])


def _resolve_work_date(work_date: date | None) -> date:
    return work_date or datetime.now().date()


def _validate_attendance_date_range(
    *,
    from_date: date,
    to_date: date,
    container: Container,
) -> None:
    now = datetime.now(timezone.utc)
    to_at = now if to_date == now.date() else datetime.combine(to_date, time.max, tzinfo=timezone.utc)
    validate_attendance_filter_range(
        from_at=datetime.combine(from_date, time.min, tzinfo=timezone.utc),
        to_at=to_at,
        settings=container.settings,
        now=now,
    )


@router.get("/events", response_model=AttendanceEventListResponse)
def list_attendance_events(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    person_id: UUID | None = Query(default=None),
    from_at: datetime | None = Query(default=None),
    to_at: datetime | None = Query(default=None),
    container: Container = Depends(get_container),
    use_case: ListAttendanceEventsUseCase = Depends(get_list_attendance_events_use_case),
) -> AttendanceEventListResponse:
    validate_attendance_filter_range(
        from_at=from_at,
        to_at=to_at,
        settings=container.settings,
    )
    result = use_case.execute(
        ListAttendanceEventsQuery(
            page=page,
            page_size=page_size,
            person_id=person_id,
            from_at=from_at,
            to_at=to_at,
        )
    )
    return AttendanceEventListResponse(
        items=[AttendanceEventItemResponse.model_validate(item, from_attributes=True) for item in result.items],
        total=result.total,
        page=result.page,
        page_size=result.page_size,
    )


@router.get("/events/{event_id}", response_model=AttendanceEventItemResponse)
def get_attendance_event(
    event_id: UUID,
    use_case: GetAttendanceEventUseCase = Depends(get_get_attendance_event_use_case),
) -> AttendanceEventItemResponse:
    return AttendanceEventItemResponse.model_validate(use_case.execute(event_id), from_attributes=True)


@router.get("/persons/{person_id}/history", response_model=AttendanceEventListResponse)
def list_person_attendance_history(
    person_id: UUID,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    from_at: datetime | None = Query(default=None),
    to_at: datetime | None = Query(default=None),
    container: Container = Depends(get_container),
    use_case: ListPersonAttendanceHistoryUseCase = Depends(get_list_person_attendance_history_use_case),
) -> AttendanceEventListResponse:
    validate_attendance_filter_range(
        from_at=from_at,
        to_at=to_at,
        settings=container.settings,
    )
    result = use_case.execute(
        ListPersonAttendanceHistoryQuery(
            person_id=person_id,
            page=page,
            page_size=page_size,
            from_at=from_at,
            to_at=to_at,
        )
    )
    return AttendanceEventListResponse(
        items=[AttendanceEventItemResponse.model_validate(item, from_attributes=True) for item in result.items],
        total=result.total,
        page=result.page,
        page_size=result.page_size,
    )


@router.get("/summary/daily", response_model=AttendanceDailySummaryResponse)
def get_daily_summary(
    work_date: date | None = Query(default=None),
    use_case: GetAttendanceDailySummaryUseCase = Depends(get_get_attendance_daily_summary_use_case),
) -> AttendanceDailySummaryResponse:
    return AttendanceDailySummaryResponse.model_validate(
        use_case.execute(_resolve_work_date(work_date)),
        from_attributes=True,
    )


@router.get("/hourly-stats", response_model=AttendanceHourlyStatsResponse)
def get_hourly_stats(
    work_date: date | None = Query(default=None),
    use_case: GetAttendanceHourlyStatsUseCase = Depends(get_get_attendance_hourly_stats_use_case),
) -> AttendanceHourlyStatsResponse:
    return AttendanceHourlyStatsResponse.model_validate(
        use_case.execute(_resolve_work_date(work_date)),
        from_attributes=True,
    )


@router.get("/presence/daily", response_model=AttendanceDailyPresenceResponse)
def get_daily_presence(
    work_date: date | None = Query(default=None),
    container: Container = Depends(get_container),
    use_case: GetAttendanceDailyPresenceUseCase = Depends(get_get_attendance_daily_presence_use_case),
) -> AttendanceDailyPresenceResponse:
    resolved_date = _resolve_work_date(work_date)
    _validate_attendance_date_range(from_date=resolved_date, to_date=resolved_date, container=container)
    return AttendanceDailyPresenceResponse.model_validate(
        use_case.execute(resolved_date),
        from_attributes=True,
    )


@router.get("/presence/report", response_model=AttendancePresenceReportResponse)
def get_presence_report(
    from_date: date = Query(...),
    to_date: date = Query(...),
    container: Container = Depends(get_container),
    use_case: GetAttendancePresenceReportUseCase = Depends(get_get_attendance_presence_report_use_case),
) -> AttendancePresenceReportResponse:
    _validate_attendance_date_range(from_date=from_date, to_date=to_date, container=container)
    return AttendancePresenceReportResponse.model_validate(
        use_case.execute(from_date=from_date, to_date=to_date),
        from_attributes=True,
    )


@router.get("/persons/{person_id}/presence-report", response_model=AttendancePersonPresenceReportResponse)
def get_person_presence_report(
    person_id: UUID,
    from_date: date = Query(...),
    to_date: date = Query(...),
    container: Container = Depends(get_container),
    use_case: GetAttendancePersonPresenceReportUseCase = Depends(get_get_attendance_person_presence_report_use_case),
) -> AttendancePersonPresenceReportResponse:
    _validate_attendance_date_range(from_date=from_date, to_date=to_date, container=container)
    return AttendancePersonPresenceReportResponse.model_validate(
        use_case.execute(person_id=person_id, from_date=from_date, to_date=to_date),
        from_attributes=True,
    )
