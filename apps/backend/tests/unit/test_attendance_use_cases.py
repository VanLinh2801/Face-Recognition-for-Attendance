from dataclasses import dataclass
from datetime import date, datetime, timezone
from uuid import uuid4

from app.application.use_cases.attendance import (
    GetAttendanceDailyPresenceUseCase,
    GetAttendanceDailySummaryUseCase,
    GetAttendanceEventUseCase,
    GetAttendanceHourlyStatsUseCase,
    GetAttendancePersonPresenceReportUseCase,
    GetAttendancePresenceReportUseCase,
    ListAttendanceEventsQuery,
    ListAttendanceEventsUseCase,
)


@dataclass
class _FakeAttendanceEvent:
    id: str
    person_id: str
    person_full_name: str
    recognized_at: datetime
    event_direction: str
    match_score: float | None
    spoof_score: float | None
    event_source: str
    is_valid: bool


@dataclass
class _FakeSummary:
    work_date: date
    total_events: int
    unique_persons: int
    total_entries: int
    total_exits: int
    unknown_count: int
    spoof_alert_count: int


@dataclass
class _FakeHourlyStat:
    hour: str
    events: int
    entries: int
    exits: int
    alerts: int


@dataclass
class _FakePresenceDay:
    person_id: str
    work_date: date
    first_event: _FakeAttendanceEvent | None
    last_event: _FakeAttendanceEvent | None
    first_seen_at: datetime | None
    last_seen_at: datetime | None
    recognition_count: int
    status: str


@dataclass
class _FakePresenceReport:
    person_id: str
    present_days: int
    late_days: int
    absent_days: int
    total_recognitions: int


class _FakeAttendanceRepository:
    def list_attendance_events(self, **kwargs):
        _ = kwargs
        item = _FakeAttendanceEvent(
            id=str(uuid4()),
            person_id=str(uuid4()),
            person_full_name="A",
            recognized_at=datetime.now(timezone.utc),
            event_direction="entry",
            match_score=0.9,
            spoof_score=0.1,
            event_source="ai",
            is_valid=True,
        )
        return [item], 1

    def get_attendance_event(self, event_id):
        _ = event_id
        return _FakeAttendanceEvent(
            id=str(uuid4()),
            person_id=str(uuid4()),
            person_full_name="A",
            recognized_at=datetime.now(timezone.utc),
            event_direction="entry",
            match_score=0.9,
            spoof_score=0.1,
            event_source="ai",
            is_valid=True,
        )

    def list_person_attendance_history(self, person_id, **kwargs):
        _ = person_id, kwargs
        return self.list_attendance_events()

    def get_daily_summary(self, work_date):
        return _FakeSummary(
            work_date=work_date,
            total_events=10,
            unique_persons=3,
            total_entries=6,
            total_exits=4,
            unknown_count=2,
            spoof_alert_count=1,
        )

    def get_hourly_stats(self, work_date):
        _ = work_date
        return [_FakeHourlyStat(hour="08:00", events=4, entries=3, exits=1, alerts=2)]

    def get_daily_presence(self, work_date):
        now = datetime.now(timezone.utc)
        event = _FakeAttendanceEvent(
            id=str(uuid4()),
            person_id=str(uuid4()),
            person_full_name="A",
            recognized_at=now,
            event_direction="entry",
            match_score=0.9,
            spoof_score=0.1,
            event_source="ai",
            is_valid=True,
        )
        return [
            _FakePresenceDay(
                person_id=event.person_id,
                work_date=work_date,
                first_event=event,
                last_event=event,
                first_seen_at=now,
                last_seen_at=now,
                recognition_count=1,
                status="present",
            )
        ]

    def get_presence_report(self, *, from_date, to_date):
        _ = from_date, to_date
        return [_FakePresenceReport(str(uuid4()), present_days=1, late_days=0, absent_days=1, total_recognitions=2)]

    def get_person_presence_report(self, *, person_id, from_date, to_date):
        _ = person_id, from_date, to_date
        return self.get_daily_presence(from_date)


def test_list_attendance_events_use_case():
    use_case = ListAttendanceEventsUseCase(_FakeAttendanceRepository())
    result = use_case.execute(ListAttendanceEventsQuery(page=1, page_size=20))
    assert result.total == 1
    assert len(result.items) == 1


def test_get_attendance_daily_summary_use_case():
    work_date = date.today()
    use_case = GetAttendanceDailySummaryUseCase(_FakeAttendanceRepository())
    summary = use_case.execute(work_date)
    assert summary.work_date == work_date
    assert summary.total_events == 10
    assert summary.unknown_count == 2


def test_get_attendance_hourly_stats_use_case():
    work_date = date.today()
    use_case = GetAttendanceHourlyStatsUseCase(_FakeAttendanceRepository())
    result = use_case.execute(work_date)
    assert result.work_date == work_date
    assert result.items[0].hour == "08:00"
    assert result.items[0].alerts == 2


def test_get_attendance_event_use_case():
    use_case = GetAttendanceEventUseCase(_FakeAttendanceRepository())
    item = use_case.execute(uuid4())
    assert item.is_valid is True


def test_get_attendance_daily_presence_use_case():
    work_date = date.today()
    use_case = GetAttendanceDailyPresenceUseCase(_FakeAttendanceRepository())
    result = use_case.execute(work_date)
    assert result.work_date == work_date
    assert result.items[0].status == "present"


def test_get_attendance_presence_report_use_case():
    work_date = date.today()
    use_case = GetAttendancePresenceReportUseCase(_FakeAttendanceRepository())
    result = use_case.execute(from_date=work_date, to_date=work_date)
    assert result.from_date == work_date
    assert result.items[0].present_days == 1


def test_get_attendance_person_presence_report_use_case():
    work_date = date.today()
    person_id = uuid4()
    use_case = GetAttendancePersonPresenceReportUseCase(_FakeAttendanceRepository())
    result = use_case.execute(person_id=person_id, from_date=work_date, to_date=work_date)
    assert result.person_id == person_id
    assert result.items[0].recognition_count == 1
