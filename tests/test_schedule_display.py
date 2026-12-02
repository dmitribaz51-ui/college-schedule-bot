from datetime import date
from datetime import time
from pathlib import Path
from tempfile import TemporaryDirectory

from unittest.mock import patch
from openpyxl import Workbook

from app.database.models import Lesson
from app.parser.excel_parser import (
    _xls_merged_values,
    parse_excel_file,
    split_lesson_text,
)
from app.services import schedule_service
from app.services.class_hour import _read_start, get_class_hour_range


def test_compact_initials_and_gym() -> None:
    parsed = split_lesson_text(
        "Физическая культура Двинянинова ИН / верхний спортивный зал"
    )
    assert (parsed.subject, parsed.teacher, parsed.room) == (
        "Физическая культура", "Двинянинова ИН", "верхний спортивный зал"
    )


def test_existing_subject_is_split_for_display() -> None:
    lesson = Lesson(subject="Технология проведения маркетинговых исследований Агаджанян ДС",
                    room="201а", lesson_number=4, source_type="changes")
    with patch.object(schedule_service.repo, "get_lessons", return_value=[lesson]):
        text = schedule_service.format_day_schedule("ТД-24-9", date(2026, 9, 14))
    assert "исследований</b>\nАгаджанян ДС/⁠201а🚪" in text
    assert lesson.subject.endswith("Агаджанян ДС")


def test_existing_gym_is_decorated() -> None:
    lesson = Lesson(subject="Физическая культура Двинянинова ИН / верхний спортивный зал",
                    lesson_number=3, source_type="changes")
    with patch.object(schedule_service.repo, "get_lessons", return_value=[lesson]):
        text = schedule_service.format_day_schedule("ТД-24-9", date(2026, 9, 11))
    assert "Физическая культура</b>\nДвинянинова ИН/верхний спортивный зал🏓" in text


def test_class_hour_uses_group_column() -> None:
    with TemporaryDirectory() as directory:
        path = Path(directory) / "schedule.xlsx"
        workbook = Workbook()
        sheet = workbook.active
        assert sheet is not None
        sheet.append(["Время", "ТД-24-9", "Ф-24-9"])
        sheet.append([time(8, 30), None, "Классный час"])
        sheet.append([time(14, 10), "Классный час", None])
        workbook.save(path)
        workbook.close()
        assert _read_start(str(path), 0, "ТД-24-9") == "14:10"
        assert _read_start(str(path), 0, "Ф-24-9") == "08:30"


def test_class_hour_is_not_first_pair() -> None:
    lesson = Lesson(subject="Классный час Бурунова НВ", room="202а",
                    lesson_number=1, source_type="changes")
    with patch.object(schedule_service.repo, "get_lessons", return_value=[lesson]), \
            patch.object(schedule_service, "get_class_hour_range",
                         return_value=("14:10", "14:45")):
        text = schedule_service.format_day_schedule("ТД-24-9", date(2026, 9, 14))
    assert "🕒 <code>14:10-14:45</code> <b>Классный час</b>\nБурунова НВ/⁠202а🚪" in text
    assert "09:15" not in text


def test_class_hour_shift_times() -> None:
    assert get_class_hour_range(None, "ТД-24-9") is None
    assert get_class_hour_range(0, "ТД-24-9") is None


def test_class_hour_at_1610_ends_at_1630() -> None:
    """В Excel у классного часа перед 5-й парой указано только 16:10."""
    lesson = Lesson(subject="Классный час Бурунова НВ", room="202а",
                    lesson_number=5, source_type="changes")
    with patch.object(schedule_service.repo, "get_lessons", return_value=[lesson]), \
            patch("app.services.class_hour.get_class_hour_start", return_value="16:10"):
        text = schedule_service.format_day_schedule("ТД-24-9", date(2026, 11, 30))

    assert "🕒 <code>16:10-16:30</code> <b>Классный час</b>" in text
    assert "16:10-16:10" not in text


def test_exam_spanning_two_pairs_is_one_lesson() -> None:
    exam = "Экзамен 10:05 МДК.02.02 Ценообразование в торговой деятельности"
    lessons = [
        Lesson(subject=exam, lesson_number=2, source_type="changes"),
        Lesson(subject=exam, teacher="Агаджанян ДС", room="205",
               lesson_number=3, source_type="changes"),
    ]
    with patch.object(schedule_service.repo, "get_lessons", return_value=lessons):
        items, _ = schedule_service.get_day_schedule(
            "ТД-24-9К-1", date(2026, 12, 1), "permskaya", 3
        )
        text = schedule_service.format_day_schedule(
            "ТД-24-9К-1", date(2026, 12, 1), "permskaya", 3
        )

    assert len(items) == 1
    number, merged, _ = items[0]
    assert number == 2
    assert merged.subject == "Экзамен МДК.02.02 Ценообразование в торговой деятельности"
    assert (merged.start_time, merged.end_time) == ("10:05", "13:25")
    assert (merged.teacher, merged.room) == ("Агаджанян ДС", "205")
    assert "2️⃣ <code>10:05-13:25</code>" in text
    assert "3️⃣" not in text
    assert "Экзамен 10:05" not in text


def test_different_exams_are_not_merged() -> None:
    lessons = [
        Lesson(subject="Экзамен 10:05 МДК.02.02 Ценообразование",
               lesson_number=2, source_type="changes"),
        Lesson(subject="Экзамен 12:00 МДК.02.02 Ценообразование",
               lesson_number=3, source_type="changes"),
    ]
    with patch.object(schedule_service.repo, "get_lessons", return_value=lessons):
        items, _ = schedule_service.get_day_schedule(
            "ТД-24-9К-1", date(2026, 12, 1), "permskaya", 3
        )

    assert [number for number, _, _ in items] == [2, 3]


def test_practice_spanning_three_pairs_is_one_lesson() -> None:
    """Практика 1–3 пара: показываем 08:30–12:00 одной строкой."""
    lessons = [
        Lesson(subject="Производственная практика", lesson_number=number,
               source_type="changes")
        for number in (1, 2, 3)
    ]
    with patch.object(schedule_service.repo, "get_lessons", return_value=lessons):
        items, _ = schedule_service.get_day_schedule(
            "ТПИ-24-9", date(2026, 12, 1), "chernyshevskogo", 3
        )
        text = schedule_service.format_day_schedule(
            "ТПИ-24-9", date(2026, 12, 1), "chernyshevskogo", 3
        )

    assert len(items) == 1
    number, merged, _ = items[0]
    assert number == 1
    assert (merged.start_time, merged.end_time) == ("08:30", "12:00")
    assert "1️⃣ <code>08:30-12:00</code> <b>Производственная практика</b>" in text
    assert "2️⃣" not in text


def test_xls_merged_values_expands_practice_only() -> None:
    class _Sheet:
        nrows = 7
        merged_cells = [(1, 4, 2, 3), (2, 4, 4, 6), (4, 6, 5, 6)]

        def cell_value(self, row: int, col: int) -> str:
            if (row, col) == (1, 2):
                return "Производственная практика"
            if (row, col) == (4, 5):
                return "Учебная практика"
            return ""

    # Горизонтальное объединение (2,4,4,6) и «Учебная практика» не трогаем.
    values = _xls_merged_values(_Sheet(), min_row=1)
    assert values == {
        (2, 2): "Производственная практика",
        (3, 2): "Производственная практика",
    }
    assert _xls_merged_values(_Sheet(), min_row=2) == {}


def test_real_xls_merged_practice_is_expanded() -> None:
    """Локальный файл: в .xls практика занимает пары 1–3, а не только первую."""
    path = (
        Path(__file__).resolve().parents[1]
        / "data/excel/chernyshevskogo/2026-09-22_schedule.xls"
    )
    if not path.is_file():
        print("  (пропущено: нет локального файла)")
        return

    schedules = parse_excel_file(path)
    schedule = next(s for s in schedules if s.group == "ТПИ-24-9")

    assert [lesson.number for lesson in schedule.lessons] == [1, 2, 3]
    assert all(
        lesson.subject == "Производственная практика"
        for lesson in schedule.lessons
    )


def test_time_cell_is_not_lesson_number() -> None:
    from app.parser.excel_parser import parse_lesson_number
    assert parse_lesson_number("14:10:00") is None
    assert parse_lesson_number("08:30:00") is None
    assert parse_lesson_number("I 09:15") == 1
    assert parse_lesson_number("3") == 3


def test_changes_replace_cancelled_base_lessons_and_room() -> None:
    base = [
        Lesson(subject="Старая пара 3", teacher="Старый", room="101",
               lesson_number=3, source_type="schedule"),
        Lesson(subject="Старая пара 4", teacher="Старый", room="204",
               lesson_number=4, source_type="schedule"),
        Lesson(subject="Отменённая пара 5", teacher="Смирнова ВЕ", room="204",
               lesson_number=5, source_type="schedule"),
    ]
    changes = [
        Lesson(subject="Прикладные компьютерные программы", teacher="Аликин АМ",
               room="305а", lesson_number=3, source_type="changes"),
        Lesson(subject="Прикладные компьютерные программы", teacher="Аликин АМ",
               room="305а", lesson_number=4, source_type="changes"),
    ]
    with patch.object(schedule_service.repo, "get_lessons", return_value=base + changes):
        items, has_changes = schedule_service.get_day_schedule(
            "ТД-24-9", date(2026, 9, 29)
        )

    assert has_changes is True
    assert [number for number, _, _ in items] == [3, 4]
    assert all(lesson.room == "305а" for _, lesson, _ in items)
