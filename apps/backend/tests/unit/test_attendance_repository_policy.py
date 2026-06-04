from datetime import date, datetime

from app.infrastructure.persistence.repositories.attendance_repository import ATTENDANCE_TIMEZONE, _is_late


def test_attendance_late_threshold_starts_after_8am():
    work_date = date(2026, 6, 4)

    assert _is_late(datetime(2026, 6, 4, 8, 0, tzinfo=ATTENDANCE_TIMEZONE), work_date) is False
    assert _is_late(datetime(2026, 6, 4, 8, 1, tzinfo=ATTENDANCE_TIMEZONE), work_date) is True
