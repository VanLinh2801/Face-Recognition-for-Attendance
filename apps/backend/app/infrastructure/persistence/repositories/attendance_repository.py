"""SQLAlchemy attendance read repository."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import case, cast, Date, distinct, func, select
from sqlalchemy.orm import Session

from app.application.interfaces.repositories.attendance_repository import AttendanceRepository
from app.domain.shared.enums import EventDirection
from app.domain.shared.enums import PersonStatus
from app.infrastructure.persistence.models.person_model import PersonModel
from app.infrastructure.persistence.models.recognition_event_model import RecognitionEventModel
from app.infrastructure.persistence.models.spoof_alert_event_model import SpoofAlertEventModel
from app.infrastructure.persistence.models.unknown_event_model import UnknownEventModel

ATTENDANCE_TIMEZONE = ZoneInfo("Asia/Bangkok")
LATE_AFTER_TIME = time(hour=8, minute=15)


@dataclass(slots=True)
class AttendanceEventView:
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


@dataclass(slots=True)
class AttendanceSummaryView:
    work_date: date
    total_events: int
    unique_persons: int
    total_entries: int
    total_exits: int
    unknown_count: int
    spoof_alert_count: int


@dataclass(slots=True)
class AttendanceHourlyStatView:
    hour: str
    events: int
    entries: int
    exits: int
    alerts: int


@dataclass(slots=True)
class AttendancePresenceDayView:
    person_id: UUID
    work_date: date
    first_event: AttendanceEventView | None
    last_event: AttendanceEventView | None
    first_seen_at: datetime | None
    last_seen_at: datetime | None
    recognition_count: int
    status: str


@dataclass(slots=True)
class AttendancePresenceReportView:
    person_id: UUID
    present_days: int
    late_days: int
    absent_days: int
    total_recognitions: int


class SqlAlchemyAttendanceRepository(AttendanceRepository):
    def __init__(self, session: Session) -> None:
        self._session = session

    def list_attendance_events(
        self,
        *,
        page: int,
        page_size: int,
        person_id: UUID | None = None,
        from_at: datetime | None = None,
        to_at: datetime | None = None,
    ) -> tuple[list[AttendanceEventView], int]:
        stmt = (
            select(
                RecognitionEventModel.id,
                RecognitionEventModel.person_id,
                PersonModel.full_name,
                RecognitionEventModel.snapshot_media_asset_id,
                RecognitionEventModel.recognized_at,
                RecognitionEventModel.event_direction,
                RecognitionEventModel.match_score,
                RecognitionEventModel.spoof_score,
                RecognitionEventModel.event_source,
                RecognitionEventModel.is_valid,
            )
            .join(PersonModel, PersonModel.id == RecognitionEventModel.person_id)
        )
        count_stmt = select(func.count()).select_from(RecognitionEventModel)
        if person_id is not None:
            stmt = stmt.where(RecognitionEventModel.person_id == person_id)
            count_stmt = count_stmt.where(RecognitionEventModel.person_id == person_id)
        if from_at is not None:
            stmt = stmt.where(RecognitionEventModel.recognized_at >= from_at)
            count_stmt = count_stmt.where(RecognitionEventModel.recognized_at >= from_at)
        if to_at is not None:
            stmt = stmt.where(RecognitionEventModel.recognized_at <= to_at)
            count_stmt = count_stmt.where(RecognitionEventModel.recognized_at <= to_at)

        stmt = stmt.order_by(RecognitionEventModel.recognized_at.desc()).offset((page - 1) * page_size).limit(page_size)
        rows = self._session.execute(stmt).all()
        total = self._session.execute(count_stmt).scalar_one()
        items = [
            AttendanceEventView(
                id=row.id,
                person_id=row.person_id,
                person_full_name=row.full_name,
                snapshot_media_asset_id=row.snapshot_media_asset_id,
                recognized_at=row.recognized_at,
                event_direction=row.event_direction,
                match_score=float(row.match_score) if row.match_score is not None else None,
                spoof_score=float(row.spoof_score) if row.spoof_score is not None else None,
                event_source=row.event_source,
                is_valid=row.is_valid,
            )
            for row in rows
        ]
        return items, total

    def get_attendance_event(self, event_id: UUID) -> AttendanceEventView | None:
        stmt = (
            select(
                RecognitionEventModel.id,
                RecognitionEventModel.person_id,
                PersonModel.full_name,
                RecognitionEventModel.snapshot_media_asset_id,
                RecognitionEventModel.recognized_at,
                RecognitionEventModel.event_direction,
                RecognitionEventModel.match_score,
                RecognitionEventModel.spoof_score,
                RecognitionEventModel.event_source,
                RecognitionEventModel.is_valid,
            )
            .join(PersonModel, PersonModel.id == RecognitionEventModel.person_id)
            .where(RecognitionEventModel.id == event_id)
        )
        row = self._session.execute(stmt).one_or_none()
        if row is None:
            return None
        return AttendanceEventView(
            id=row.id,
            person_id=row.person_id,
            person_full_name=row.full_name,
            snapshot_media_asset_id=row.snapshot_media_asset_id,
            recognized_at=row.recognized_at,
            event_direction=row.event_direction,
            match_score=float(row.match_score) if row.match_score is not None else None,
            spoof_score=float(row.spoof_score) if row.spoof_score is not None else None,
            event_source=row.event_source,
            is_valid=row.is_valid,
        )

    def list_person_attendance_history(
        self,
        person_id: UUID,
        *,
        page: int,
        page_size: int,
        from_at: datetime | None = None,
        to_at: datetime | None = None,
    ) -> tuple[list[AttendanceEventView], int]:
        return self.list_attendance_events(
            page=page,
            page_size=page_size,
            person_id=person_id,
            from_at=from_at,
            to_at=to_at,
        )

    def get_daily_summary(self, work_date: date) -> AttendanceSummaryView:
        unknown_count_subquery = (
            select(func.count(UnknownEventModel.id))
            .where(cast(UnknownEventModel.detected_at, Date) == work_date)
            .scalar_subquery()
        )
        spoof_count_subquery = (
            select(func.count(SpoofAlertEventModel.id))
            .where(cast(SpoofAlertEventModel.detected_at, Date) == work_date)
            .scalar_subquery()
        )
        stmt = select(
            func.count(RecognitionEventModel.id).label("total_events"),
            func.count(distinct(RecognitionEventModel.person_id)).label("unique_persons"),
            func.coalesce(
                func.sum(
                    case((RecognitionEventModel.event_direction == EventDirection.ENTRY, 1), else_=0)
                ),
                0,
            ).label("total_entries"),
            func.coalesce(
                func.sum(
                    case((RecognitionEventModel.event_direction == EventDirection.EXIT, 1), else_=0)
                ),
                0,
            ).label("total_exits"),
            func.coalesce(unknown_count_subquery, 0).label("unknown_count"),
            func.coalesce(spoof_count_subquery, 0).label("spoof_alert_count"),
        ).where(cast(RecognitionEventModel.recognized_at, Date) == work_date)
        row = self._session.execute(stmt).one()
        return AttendanceSummaryView(
            work_date=work_date,
            total_events=int(row.total_events or 0),
            unique_persons=int(row.unique_persons or 0),
            total_entries=int(row.total_entries or 0),
            total_exits=int(row.total_exits or 0),
            unknown_count=int(row.unknown_count or 0),
            spoof_alert_count=int(row.spoof_alert_count or 0),
        )

    def get_hourly_stats(self, work_date: date) -> list[AttendanceHourlyStatView]:
        recognition_stmt = (
            select(
                func.extract("hour", RecognitionEventModel.recognized_at).label("hour"),
                func.count(RecognitionEventModel.id).label("events"),
                func.coalesce(
                    func.sum(case((RecognitionEventModel.event_direction == EventDirection.ENTRY, 1), else_=0)),
                    0,
                ).label("entries"),
                func.coalesce(
                    func.sum(case((RecognitionEventModel.event_direction == EventDirection.EXIT, 1), else_=0)),
                    0,
                ).label("exits"),
            )
            .where(
                cast(RecognitionEventModel.recognized_at, Date) == work_date,
                RecognitionEventModel.is_valid.is_(True),
            )
            .group_by(func.extract("hour", RecognitionEventModel.recognized_at))
        )
        unknown_stmt = (
            select(
                func.extract("hour", UnknownEventModel.detected_at).label("hour"),
                func.count(UnknownEventModel.id).label("alerts"),
            )
            .where(cast(UnknownEventModel.detected_at, Date) == work_date)
            .group_by(func.extract("hour", UnknownEventModel.detected_at))
        )
        spoof_stmt = (
            select(
                func.extract("hour", SpoofAlertEventModel.detected_at).label("hour"),
                func.count(SpoofAlertEventModel.id).label("alerts"),
            )
            .where(cast(SpoofAlertEventModel.detected_at, Date) == work_date)
            .group_by(func.extract("hour", SpoofAlertEventModel.detected_at))
        )

        recognition_rows = self._session.execute(recognition_stmt).all()
        unknown_rows = self._session.execute(unknown_stmt).all()
        spoof_rows = self._session.execute(spoof_stmt).all()

        buckets = {
            hour: AttendanceHourlyStatView(
                hour=f"{hour:02d}:00",
                events=0,
                entries=0,
                exits=0,
                alerts=0,
            )
            for hour in range(24)
        }

        for row in recognition_rows:
            hour = int(row.hour)
            buckets[hour].events = int(row.events or 0)
            buckets[hour].entries = int(row.entries or 0)
            buckets[hour].exits = int(row.exits or 0)

        for row in unknown_rows:
            hour = int(row.hour)
            buckets[hour].alerts += int(row.alerts or 0)

        for row in spoof_rows:
            hour = int(row.hour)
            buckets[hour].alerts += int(row.alerts or 0)

        return [buckets[hour] for hour in range(24)]

    def get_daily_presence(self, work_date: date) -> list[AttendancePresenceDayView]:
        person_ids = self._list_active_person_ids()
        events_by_person = self._list_valid_events_grouped(
            from_date=work_date,
            to_date=work_date,
        )
        return [
            self._build_presence_day(
                person_id,
                work_date,
                events_by_person.get((person_id, work_date), []),
            )
            for person_id in person_ids
        ]

    def get_presence_report(self, *, from_date: date, to_date: date) -> list[AttendancePresenceReportView]:
        person_ids = self._list_active_person_ids()
        report_dates = _date_range(from_date, to_date)
        events_by_person = self._list_valid_events_grouped(from_date=from_date, to_date=to_date)
        rows: list[AttendancePresenceReportView] = []

        for person_id in person_ids:
            present_days = 0
            late_days = 0
            absent_days = 0
            total_recognitions = 0

            for work_date in report_dates:
                day = self._build_presence_day(
                    person_id,
                    work_date,
                    events_by_person.get((person_id, work_date), []),
                )
                if day.status in {"present", "late"}:
                    present_days += 1
                if day.status == "late":
                    late_days += 1
                if day.status == "absent":
                    absent_days += 1
                total_recognitions += day.recognition_count

            rows.append(
                AttendancePresenceReportView(
                    person_id=person_id,
                    present_days=present_days,
                    late_days=late_days,
                    absent_days=absent_days,
                    total_recognitions=total_recognitions,
                )
            )

        return rows

    def get_person_presence_report(
        self,
        *,
        person_id: UUID,
        from_date: date,
        to_date: date,
    ) -> list[AttendancePresenceDayView]:
        report_dates = _date_range(from_date, to_date)
        events_by_person = self._list_valid_events_grouped(
            from_date=from_date,
            to_date=to_date,
            person_id=person_id,
        )
        return [
            self._build_presence_day(person_id, work_date, events_by_person.get((person_id, work_date), []))
            for work_date in report_dates
        ]

    def _list_active_person_ids(self) -> list[UUID]:
        stmt = (
            select(PersonModel.id)
            .where(PersonModel.status == PersonStatus.ACTIVE)
            .order_by(PersonModel.full_name.asc())
        )
        return list(self._session.execute(stmt).scalars().all())

    def _list_valid_events_grouped(
        self,
        *,
        from_date: date,
        to_date: date,
        person_id: UUID | None = None,
    ) -> dict[tuple[UUID, date], list[AttendanceEventView]]:
        from_at, to_at = _utc_bounds_for_local_dates(from_date, to_date)
        stmt = (
            select(
                RecognitionEventModel.id,
                RecognitionEventModel.person_id,
                PersonModel.full_name,
                RecognitionEventModel.snapshot_media_asset_id,
                RecognitionEventModel.recognized_at,
                RecognitionEventModel.event_direction,
                RecognitionEventModel.match_score,
                RecognitionEventModel.spoof_score,
                RecognitionEventModel.event_source,
                RecognitionEventModel.is_valid,
            )
            .join(PersonModel, PersonModel.id == RecognitionEventModel.person_id)
            .where(
                RecognitionEventModel.recognized_at >= from_at,
                RecognitionEventModel.recognized_at <= to_at,
                RecognitionEventModel.is_valid.is_(True),
            )
            .order_by(RecognitionEventModel.person_id.asc(), RecognitionEventModel.recognized_at.asc())
        )
        if person_id is not None:
            stmt = stmt.where(RecognitionEventModel.person_id == person_id)

        grouped: dict[tuple[UUID, date], list[AttendanceEventView]] = {}
        for row in self._session.execute(stmt).all():
            event = AttendanceEventView(
                id=row.id,
                person_id=row.person_id,
                person_full_name=row.full_name,
                snapshot_media_asset_id=row.snapshot_media_asset_id,
                recognized_at=row.recognized_at,
                event_direction=row.event_direction,
                match_score=float(row.match_score) if row.match_score is not None else None,
                spoof_score=float(row.spoof_score) if row.spoof_score is not None else None,
                event_source=row.event_source,
                is_valid=row.is_valid,
            )
            grouped.setdefault((event.person_id, _event_work_date(event.recognized_at)), []).append(event)
        return grouped

    def _build_presence_day(
        self,
        person_id: UUID,
        work_date: date,
        events: list[AttendanceEventView],
    ) -> AttendancePresenceDayView:
        first_event = events[0] if events else None
        last_event = events[-1] if events else None
        status = "absent"
        if first_event is not None:
            status = "late" if _is_late(first_event.recognized_at, work_date) else "present"

        return AttendancePresenceDayView(
            person_id=person_id,
            work_date=work_date,
            first_event=first_event,
            last_event=last_event,
            first_seen_at=first_event.recognized_at if first_event else None,
            last_seen_at=last_event.recognized_at if last_event else None,
            recognition_count=len(events),
            status=status,
        )


def _date_range(from_date: date, to_date: date) -> list[date]:
    days = (to_date - from_date).days
    return [from_date + timedelta(days=offset) for offset in range(days + 1)]


def _is_late(recognized_at: datetime, work_date: date) -> bool:
    threshold = datetime.combine(work_date, LATE_AFTER_TIME, tzinfo=ATTENDANCE_TIMEZONE)
    return _to_attendance_timezone(recognized_at) > threshold


def _event_work_date(recognized_at: datetime) -> date:
    return _to_attendance_timezone(recognized_at).date()


def _to_attendance_timezone(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc).astimezone(ATTENDANCE_TIMEZONE)
    return value.astimezone(ATTENDANCE_TIMEZONE)


def _utc_bounds_for_local_dates(from_date: date, to_date: date) -> tuple[datetime, datetime]:
    local_start = datetime.combine(from_date, time.min, tzinfo=ATTENDANCE_TIMEZONE)
    local_end = datetime.combine(to_date, time.max, tzinfo=ATTENDANCE_TIMEZONE)
    return local_start.astimezone(timezone.utc), local_end.astimezone(timezone.utc)
