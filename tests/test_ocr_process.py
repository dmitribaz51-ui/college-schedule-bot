"""Тесты сериализации результата OCR между процессами."""
from __future__ import annotations

from datetime import date

from app.parser.excel_parser import GroupSchedule, ParsedLesson
from app.parser.ocr_process import schedules_from_payload, schedules_to_payload


def test_ocr_payload_roundtrip():
    schedules = [
        GroupSchedule(
            group="ТД-24-9 зо",
            schedule_date=date(2026, 12, 11),
            course=3,
            lessons=[
                ParsedLesson(
                    number=3,
                    subject="МДК.02.02",
                    teacher="Агаджанян ДС",
                    room="202а",
                    notes="с 12:00",
                    start_time="12:00",
                    end_time="13:25",
                )
            ],
        )
    ]

    restored = schedules_from_payload(schedules_to_payload(schedules))

    assert len(restored) == 1
    assert restored[0].group == "ТД-24-9 зо"
    assert restored[0].schedule_date == date(2026, 12, 11)
    assert restored[0].course == 3
    assert restored[0].lessons[0].to_dict() == {
        "number": 3,
        "subject": "МДК.02.02",
        "teacher": "Агаджанян ДС",
        "room": "202а",
        "notes": "с 12:00",
        "start_time": "12:00",
        "end_time": "13:25",
    }


def test_ocr_payload_allows_no_date():
    schedules = [GroupSchedule(group="Л-24-9 зо", schedule_date=None)]
    payload = schedules_to_payload(schedules)
    assert payload[0]["schedule_date"] is None
    assert schedules_from_payload(payload)[0].schedule_date is None
