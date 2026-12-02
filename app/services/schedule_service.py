"""Формирование текста расписания для Telegram + наложение изменений."""
from __future__ import annotations

import re
from copy import copy
from datetime import date, timedelta

from app.database import repository as repo
from app.parser.excel_parser import (
    MIDDAY_CLASS_HOUR,
    PRACTICE_LABEL_RE,
    normalize_subject_room,
    split_lesson_text,
    split_teacher_room_pairs,
)
from app.services.bell_times import get_lesson_time_range
from app.services.class_hour import get_class_hour_range
from app.utils import human_date, get_lesson_times, is_part_time_group

NUMBER_EMOJI = {
    0: "0️⃣", 1: "1️⃣", 2: "2️⃣", 3: "3️⃣", 4: "4️⃣",
    5: "5️⃣", 6: "6️⃣", 7: "7️⃣", 8: "8️⃣",
}

# Экзамен в Excel часто занимает несколько пар: ячейка с «Экзамен 10:05 …»
# объединена по вертикали, а в каждой строке повторяется один и тот же текст.
# В базе такие строки лежат как пары 2 и 3; для студента это один экзамен
# с диапазоном 10:05–13:25, а не две отдельные пары.
EXAM_LABEL_RE = (
    r"(?:Экзамен|Диф\.?\s*зач[её]т|Дифференцированный\s+зач[её]т"
    r"|Квалификационный\s+экзамен)"
)
EXAM_START_RE = re.compile(
    rf"^\s*(?P<label>{EXAM_LABEL_RE})\s+"
    r"(?P<time>\d{1,2}[:.]\d{2})(?:\s+|$)",
    re.IGNORECASE,
)


def _exam_info(subject: str | None) -> tuple[str, str] | None:
    """Возвращает (предмет без встроенного времени, начало экзамена)."""
    text = subject or ""
    match = EXAM_START_RE.match(text)
    if not match:
        return None
    rest = text[match.end():].strip()
    cleaned = f"{match.group('label')} {rest}".strip()
    return cleaned, match.group("time").replace(".", ":")


def _normalized_subject(subject: str | None) -> str:
    return " ".join((subject or "").split())


def _lesson_time_range(lesson, number: int, group: str, day: date,
                       faculty: str, course: int | None):
    """Время пары для показа: из БД/файла звонков либо из расписания звонков."""
    if lesson.start_time:
        return lesson.start_time, lesson.end_time
    if "классный час" in (lesson.subject or "").lower():
        return _class_hour_range(lesson, group)
    lesson_times = get_lesson_times(day, faculty, course)
    return get_lesson_time_range(lesson.source_file_id, group, number) or lesson_times.get(number)


def _merge_exam_pairs(items: list[tuple], group: str, day: date,
                      faculty: str, course: int | None) -> list[tuple]:
    """Схлопывает несколько строк одного экзамена в одну пару.

    Признак одной записи: соседние номера пар и одинаковый текст
    «Экзамен ЧЧ:ММ …». Одиночные пары и заочка не затрагиваются.
    """
    if is_part_time_group(group):
        return items

    by_number = {number: (lesson, changed) for number, lesson, changed in items}
    consumed: set[int] = set()
    result: list[tuple] = []

    for number, lesson, changed in items:
        if number in consumed:
            continue

        info = _exam_info(lesson.subject)
        if info is None or lesson.start_time:
            result.append((number, lesson, changed))
            continue

        run = [(number, lesson, changed)]
        next_number = number + 1
        while next_number in by_number:
            next_lesson, next_changed = by_number[next_number]
            next_info = _exam_info(next_lesson.subject)
            if (
                next_info is None
                or next_lesson.start_time
                or next_info[1] != info[1]
                or _normalized_subject(next_info[0]) != _normalized_subject(info[0])
            ):
                break
            run.append((next_number, next_lesson, next_changed))
            next_number += 1

        if len(run) == 1:
            result.append((number, lesson, changed))
            continue

        first_range = _lesson_time_range(run[0][1], run[0][0], group, day, faculty, course)
        last_range = _lesson_time_range(run[-1][1], run[-1][0], group, day, faculty, course)
        if not first_range or not first_range[0] or not last_range or not last_range[1]:
            # Не рискуем потерять пары, если звонки не найдены.
            result.append((number, lesson, changed))
            continue

        merged = copy(lesson)
        merged.subject = info[0]
        merged.teacher = next((item.teacher for _, item, _ in run if item.teacher), None)
        merged.room = next((item.room for _, item, _ in run if item.room), None)
        notes = []
        for _, item, _ in run:
            if item.notes and item.notes not in notes:
                notes.append(item.notes)
        merged.notes = "; ".join(notes) or None
        # Начало берём из самого экзамена («Экзамен 10:05»), конец — из
        # последней пары, которую он занимает.
        merged.start_time, merged.end_time = info[1], last_range[1]
        result.append((number, merged, any(item_changed for _, _, item_changed in run)))
        consumed.update(item_number for item_number, _, _ in run[1:])

    return result


def _merge_practice_pairs(items: list[tuple], group: str, day: date,
                          faculty: str, course: int | None) -> list[tuple]:
    """Схлопывает несколько строк производственной практики в одну.

    В .xls ячейка «Производственная практика» часто объединена по вертикали.
    После разворота она даёт пары 1, 2 и 3 с одинаковым текстом. Для студента
    это одна практика с 08:30 до 12:00 (начало последней занятой пары), а не
    три одинаковые строки. Заочку и обычные пары не затрагиваем.
    """
    if is_part_time_group(group):
        return items

    by_number = {number: (lesson, changed) for number, lesson, changed in items}
    consumed: set[int] = set()
    result: list[tuple] = []

    for number, lesson, changed in items:
        if number in consumed:
            continue

        if not PRACTICE_LABEL_RE.match(lesson.subject or "") or lesson.start_time:
            result.append((number, lesson, changed))
            continue

        run = [(number, lesson, changed)]
        next_number = number + 1
        while next_number in by_number:
            next_lesson, next_changed = by_number[next_number]
            if (
                not PRACTICE_LABEL_RE.match(next_lesson.subject or "")
                or next_lesson.start_time
                or _normalized_subject(next_lesson.subject)
                != _normalized_subject(lesson.subject)
                or (next_lesson.teacher or "") != (lesson.teacher or "")
                or (next_lesson.room or "") != (lesson.room or "")
            ):
                break
            run.append((next_number, next_lesson, next_changed))
            next_number += 1

        if len(run) == 1:
            result.append((number, lesson, changed))
            continue

        first_range = _lesson_time_range(run[0][1], run[0][0], group, day, faculty, course)
        last_range = _lesson_time_range(run[-1][1], run[-1][0], group, day, faculty, course)
        if not first_range or not first_range[0] or not last_range or not last_range[0]:
            # Не рискуем потерять пары, если звонки не найдены.
            result.append((number, lesson, changed))
            continue

        merged = copy(lesson)
        notes = []
        for _, item, _ in run:
            if item.notes and item.notes not in notes:
                notes.append(item.notes)
        merged.notes = "; ".join(notes) or None
        # Конец практики — начало последней занятой пары: в таких файлах
        # объединение доходит до строки 12:00, а не до конца 3-й пары.
        merged.start_time, merged.end_time = first_range[0], last_range[0]
        result.append((number, merged, any(item_changed for _, _, item_changed in run)))
        consumed.update(item_number for item_number, _, _ in run[1:])

    return result


def _room_emoji(room: str, faculty: str) -> str:
    room_low = room.lower()
    if faculty == "chernyshevskogo" and "тренаж" in room_low:
        return "🏋️‍♂️"
    if "спорт" in room_low or room_low == "с/з":
        return "🏓"
    return "🚪"


def _room_text(room: str) -> str:
    """Невидимый знак перед цифрой, чтобы Telegram не делал телефонную ссылку."""
    return ("⁠" + room) if room[:1].isdigit() else room


def _teacher_room_groups(
    teacher: str | None, room: str | None
) -> list[tuple[str | None, str | None]]:
    """Группирует несколько пар по кабинету: «106А — Мишарина, Омелина».

    Для обычного урока с одной парой возвращает её как есть — вывод не меняется.
    """
    pairs = split_teacher_room_pairs(teacher, room)
    if not pairs:
        return [(teacher, room)] if (teacher or room) else []

    grouped: dict[str, list[str]] = {}
    for pair_teacher, pair_room in pairs:
        grouped.setdefault(pair_room, []).append(pair_teacher)
    return [(', '.join(names), pair_room) for pair_room, names in grouped.items()]


def _day_teacher_room_lines(
    teacher: str | None, room: str | None, faculty: str
) -> list[str]:
    groups = _teacher_room_groups(teacher, room)
    # Для нескольких подгрупп пробелы вокруг «/» читаются заметно легче;
    # одиночную пару оставляем в прежнем формате «Преподаватель/кабинет».
    separator = " / " if len(groups) > 1 else "/"
    lines: list[str] = []
    for group_teacher, group_room in groups:
        parts: list[str] = []
        if group_teacher:
            parts.append(group_teacher)
        if group_room:
            parts.append(f"{_room_text(group_room)}{_room_emoji(group_room, faculty)}")
        if parts:
            lines.append(separator.join(parts))
    return lines


# Время классного часа, если его не удалось вытащить из исходного файла (.xls):
# 0 — утренний, 90 — классный час середины дня (14:10-14:45).
CLASS_HOUR_FALLBACK = {
    0: ("08:30", "09:10"),
    MIDDAY_CLASS_HOUR: ("14:10", "14:45"),
}


def _class_hour_range(lesson, group: str) -> tuple[str, str] | None:
    """(начало, конец) классного часа: из исходного файла либо по номеру записи."""
    time_range = get_class_hour_range(lesson.source_file_id, group)
    if time_range:
        return time_range
    return CLASS_HOUR_FALLBACK.get(lesson.lesson_number)


def get_day_schedule(group: str, day: date, faculty: str = "permskaya", course: int | None = None) -> tuple[list[tuple], bool]:
    """Возвращает (список пар, были_ли_изменения).

    Логика ТЗ: основное расписание + последние изменения = актуальное.
    """
    rows = []
    for stored in repo.get_lessons(day, group, faculty):
        lesson = copy(stored)
        parsed = split_lesson_text(stored.subject or "")
        subject = parsed.subject or stored.subject
        teacher = stored.teacher or parsed.teacher
        room = stored.room
        if parsed.room:
            if not room:
                room = parsed.room
            elif parsed.room != room:
                existing = [p.strip() for p in room.split("&") if p.strip()]
                for part in [p.strip() for p in parsed.room.split("&") if p.strip()]:
                    if part not in existing:
                        existing.append(part)
                room = " & ".join(existing)
        # legacy-строки из БД: «... деятельности 302а» + room «305а»
        # -> предмет без номера, кабинеты «302а & 305а» (сразу видно в боте,
        # без принудительной перепарсировки файлов через админку)
        subject, room = normalize_subject_room(subject, room)
        lesson.subject = subject
        lesson.teacher = teacher
        lesson.room = room
        lesson.notes = stored.notes or parsed.notes
        rows.append(lesson)

    base = {l.lesson_number: l for l in rows if l.source_type == "schedule"}
    changes = {l.lesson_number: l for l in rows if l.source_type == "changes"}

    # Файл изменений для группы является актуальным расписанием дня целиком.
    # Поэтому отменённые пары, которых в нём нет, нельзя оставлять из базы.
    merged = dict(changes) if changes else dict(base)

    def _item_sort_key(item: tuple[int, any, bool]) -> tuple[str, int]:
        number, lesson, _ = item
        if lesson.start_time:
            return (lesson.start_time, number)
        is_class_hour = "классный час" in (lesson.subject or "").lower()
        if is_class_hour:
            time_range = _class_hour_range(lesson, group)
            if time_range and time_range[0]:
                return (time_range[0], number)
        lesson_times = get_lesson_times(day, faculty, course)
        file_time = get_lesson_time_range(lesson.source_file_id, group, number)
        if file_time:
            return (file_time[0], number)
        if number in lesson_times:
            return (lesson_times[number][0], number)
        return (f"{number:02d}:00", number)

    items = [(number, merged[number], number in changes) for number in sorted(merged)]
    items.sort(key=_item_sort_key)
    items = _merge_exam_pairs(items, group, day, faculty, course)
    items = _merge_practice_pairs(items, group, day, faculty, course)
    return items, bool(changes)


def format_day_schedule(group: str, day: date, faculty: str = "permskaya", course: int | None = None) -> str:
    items, has_changes = get_day_schedule(group, day, faculty, course)

    header = [f"📅 <b>Расписание на {human_date(day)}</b>", f"👨‍🎓 Группа: <b>{group}</b>"]

    # Особое уведомление для пятницы 02.10.2026 (разово): расписание по часу
    if day == date(2026, 10, 2):
        header.append("⏰ <i>В эту пятницу расписание звонков — по часу (как в субботу)</i>")

    if has_changes:
        header.append("⚠️ <i>С учётом опубликованных изменений</i>")

    # 03.10.2026 (суббота) — выходной для всех: на Чернышевского «ЭПОС»,
    # на Пермской пар тоже нет.
    if day == date(2026, 10, 3):
        header.append("")
        header.append("Сегодня выходной 🎉")
        return "\n".join(header)

    if not items:
        header.append("")
        # Воскресенье — специальное сообщение
        if day.weekday() == 6:  # 6 = воскресенье
            header.append("Воскресенье — выходной 🎉")
        else:
            header.append("На этот день расписание не найдено.")
        return "\n".join(header)

    lines = header + [""]
    lesson_times = get_lesson_times(day, faculty, course)
    
    for number, lesson, changed in items:
        subject_raw = lesson.subject or "—"
        if "орг. собрание" in subject_raw.lower():
            org_line = "📌 <b>ОРГ. СОБРАНИЕ</b>"
            if lesson.start_time:
                if lesson.end_time:
                    org_line += f" <code>{lesson.start_time}-{lesson.end_time}</code>"
                else:
                    org_line += f" <code>{lesson.start_time}</code>"
            if lesson.room:
                room_text = lesson.room
                if room_text[:1].isdigit():
                    room_text = "⁠" + room_text
                org_line += f" 🚪{room_text}"
            lines.append(org_line)
            lines.append("")
            continue

        emoji = NUMBER_EMOJI.get(number, f"{number}.")
        
        # Добавляем время пары
        time_str = ""
        is_class_hour = "классный час" in subject_raw.lower()
        if lesson.start_time:
            if lesson.end_time:
                time_str = f" <code>{lesson.start_time}-{lesson.end_time}</code>"
            else:
                time_str = f" <code>{lesson.start_time}</code>"
        elif is_class_hour:
            emoji = "🕒"
            time_range = _class_hour_range(lesson, group)
            if time_range:
                time_str = f" <code>{time_range[0]}-{time_range[1]}</code>"
        else:
            time_range = get_lesson_time_range(lesson.source_file_id, group, number)
            time_range = time_range or lesson_times.get(number)
            if time_range:
                start, end = time_range
                time_str = f" <code>{start}-{end}</code>"
        
        # «проф.ком», «проф.деят» Telegram принимает за адрес сайта и красит
        # синим. Невидимый знак после точки ломает автоопределение ссылки.
        subject = re.sub(r"\.(?=[А-Яа-яA-Za-z])", ".⁠", subject_raw)
        lines.append(f"{emoji}{time_str} <b>{subject}</b>")
        
        # Преподаватель и кабинет в одной строке. Если в ячейке было
        # несколько подгрупп, выводим по строке на кабинет:
        # «Мишарина С.А., Омелина И.Л. / 106А», «Баталова Ю.П. / 303» …
        lines.extend(_day_teacher_room_lines(lesson.teacher, lesson.room, faculty))
        
        if lesson.notes:
            lines.append(f"    📝 {lesson.notes}")
        lines.append("")
    return "\n".join(lines).strip()


WEEKDAY_SHORT = ("Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс")


def _week_label(start: date, end: date) -> str:
    if start.year == end.year:
        return f"{start.strftime('%d.%m')}–{end.strftime('%d.%m.%Y')}"
    return f"{start.strftime('%d.%m.%Y')}–{end.strftime('%d.%m.%Y')}"


def _week_room(room: str) -> str:
    text = room
    if text[:1].isdigit():
        text = "⁠" + text
    return f"🚪{text}"


def format_week_schedule(
    group: str,
    week_start: date,
    faculty: str = "permskaya",
    course: int | None = None,
) -> str:
    """Компактное расписание заочки на неделю (Пн–Сб) одним текстом."""
    week_end = week_start + timedelta(days=5)
    lines = [
        f"📅 <b>Заочка, {_week_label(week_start, week_end)}</b>",
        f"👨‍🎓 Группа: <b>{group}</b>",
        "",
        "⚠️ <i>Напоминание из расписания: студенты с финансовой "
        "задолженностью к занятиям не допускаются.</i>",
        "",
    ]

    has_any = False
    for offset in range(6):
        day = week_start + timedelta(days=offset)
        items, _ = get_day_schedule(group, day, faculty, course)
        lines.append(f"<b>{WEEKDAY_SHORT[day.weekday()]} {day.strftime('%d.%m')}</b>")
        if not items:
            lines.append("нет занятий")
            lines.append("")
            continue

        has_any = True
        lesson_times = get_lesson_times(day, faculty, course)
        for number, lesson, _ in items:
            subject_raw = lesson.subject or "—"
            if "орг. собрание" in subject_raw.lower():
                org_line = "📌 <b>ОРГ. СОБРАНИЕ</b>"
                if lesson.start_time:
                    if lesson.end_time:
                        org_line += f" <code>{lesson.start_time}-{lesson.end_time}</code>"
                    else:
                        org_line += f" <code>{lesson.start_time}</code>"
                if lesson.room:
                    org_line += f" {_week_room(lesson.room)}"
                lines.append(org_line)
                continue

            if lesson.start_time:
                if lesson.end_time:
                    time_text = f"{lesson.start_time}-{lesson.end_time}"
                else:
                    time_text = lesson.start_time
            else:
                time_range = get_lesson_time_range(lesson.source_file_id, group, number)
                time_range = time_range or lesson_times.get(number)
                time_text = f"{time_range[0]}-{time_range[1]}" if time_range else ""

            emoji = NUMBER_EMOJI.get(number, f"{number}.")
            subject = re.sub(r"\.(?=[А-Яа-яA-Za-z])", ".⁠", subject_raw)
            line = f"{emoji}"
            if time_text:
                line += f" <code>{time_text}</code>"
            line += f" <b>{subject}</b>"

            groups = _teacher_room_groups(lesson.teacher, lesson.room)
            if len(groups) > 1:
                # Несколько подгрупп: пары идут отдельными строками под парой,
                # чтобы не растягивать одну строку на весь экран.
                lines.append(line)
                for group_teacher, group_room in groups:
                    detail_parts: list[str] = []
                    if group_teacher:
                        detail_parts.append(group_teacher)
                    if group_room:
                        detail_parts.append(_week_room(group_room))
                    if detail_parts:
                        lines.append("   " + " — ".join(detail_parts))
            else:
                if lesson.teacher:
                    line += f" — {lesson.teacher}"
                if lesson.room:
                    room_text = _week_room(lesson.room)
                    line += f", {room_text}" if lesson.teacher else f" — {room_text}"
                lines.append(line)
        lines.append("")

    if not has_any:
        lines.append("На эту неделю расписание не найдено.")
    return "\n".join(lines).strip()


def format_recent_changes(group: str | None = None, limit: int = 5) -> str:
    files = repo.get_recent_files(limit=limit, file_type="changes")
    if not files:
        return "⚠️ Файлы изменений пока не обнаружены."

    lines = ["⚠️ <b>Последние файлы изменений</b>", ""]
    for item in files:
        day = item.schedule_date.strftime("%d.%m.%Y") if item.schedule_date else "дата не указана"
        status = "✅" if item.processed else "⏳"
        lines.append(f"{status} 📅 {day} — {item.title}")
    if group:
        lines += [
            "",
            f"Чтобы увидеть актуальное расписание группы {group}, "
            "нажмите «📍 Сегодня» или «📆 Завтра».",
        ]
    return "\n".join(lines)
