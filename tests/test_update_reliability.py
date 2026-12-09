"""Регрессии надёжности обновлений расписания.

Пятница 11.12.2026 не появилась, хотя суббота 12.12 уже была. Сайт отдаёт
ссылки новыми сверху, а бот обрабатывал их в том же порядке: сначала
суббота, потом пятница. Если рассылка по субботе затягивалась, пятница
оставалась непрочитанной до ручной проверки. Плюс свежие changes-файлы
могли быть пропущены по кэшу уже известного URL.
"""
from __future__ import annotations

from datetime import date
from types import SimpleNamespace

import pytest

from app.database import database as db
from app.parser.excel_downloader import DownloadResult, _unique_path
from app.parser.excel_parser import GroupSchedule, ParsedLesson
from app.parser.website_parser import ScheduleLink
from app.services import update_service as us


def _link(
    day: date | None,
    *,
    file_type: str = "changes",
    title: str = "Изменения",
    url: str | None = None,
) -> ScheduleLink:
    return ScheduleLink(
        title=title,
        file_type=file_type,
        schedule_date=day,
        url=url or f"https://example.test/{day}.xlsx",
    )


def test_current_changes_are_not_skipped_by_url_cache():
    today = date(2026, 12, 9)
    link = _link(date(2026, 12, 11), url="https://example.test/8034file.xlsx")
    assert us._is_current_excel_changes(link, "permskaya", today) is True
    assert (
        us._should_skip_link(
            link,
            "permskaya",
            {link.url},
            set(),
            force_reprocess=False,
            today=today,
        )
        is False
    )


def test_old_changes_can_still_use_url_cache():
    today = date(2026, 12, 9)
    link = _link(date(2026, 11, 1))
    assert us._is_current_excel_changes(link, "permskaya", today) is False
    assert (
        us._should_skip_link(
            link,
            "permskaya",
            {link.url},
            set(),
            force_reprocess=False,
            today=today,
        )
        is True
    )


def test_zao_pdf_is_not_forced_by_excel_refresh():
    link = _link(date(2026, 12, 11), file_type="schedule")
    assert us._is_current_excel_changes(link, "zaochnoe", date(2026, 12, 9)) is False


def test_links_are_sorted_old_changes_first():
    old = ("permskaya", _link(date(2026, 12, 11), title="Пятница"))
    new = ("permskaya", _link(date(2026, 12, 12), title="Суббота"))
    base = ("permskaya", _link(None, file_type="schedule", title="База"))
    ordered = sorted([new, old, base], key=us._link_sort_key)
    assert [item[1].title for item in ordered] == ["Пятница", "Суббота", "База"]


def test_current_changes_overwrite_same_file_instead_of_copy(tmp_path):
    name = "2026-12-11_changes.xlsx"
    first = _unique_path(tmp_path, name, replace_existing=True)
    first.write_bytes(b"old")
    again = _unique_path(tmp_path, name, replace_existing=True)
    assert again == first
    assert not (tmp_path / "2026-12-11_changes_2.xlsx").exists()


def _schedule(group: str, day: date) -> GroupSchedule:
    return GroupSchedule(
        group=group,
        schedule_date=day,
        course=3,
        lessons=[
            ParsedLesson(
                number=3,
                subject="МДК.02.02",
                teacher="Агаджанян ДС",
                room="202а",
            )
        ],
    )


@pytest.mark.anyio
async def test_repeated_current_file_does_not_duplicate_notifications(
    monkeypatch, tmp_path
):
    db.init_db("sqlite:///:memory:")
    link = _link(date(2026, 12, 11), title="Повторная проверка")
    path = tmp_path / "changes.xlsx"
    path.write_bytes(b"fake")
    calls: list[date] = []

    async def fake_download(url, dest_dir, file_name, **kwargs):
        assert kwargs.get("replace_existing") is True
        return DownloadResult(
            path=path,
            size=4,
            sha256="same-hash",
            sheet_names=[],
        )

    async def fake_notify(bot, *, schedule_date, groups, title, is_new=False):
        calls.append(schedule_date)
        return len(groups)

    monkeypatch.setattr(us, "download_excel", fake_download)
    monkeypatch.setattr(
        us,
        "parse_excel_file",
        lambda file_path, default_date=None: [
            _schedule("ТД-24-9", date(2026, 12, 11))
        ],
    )
    monkeypatch.setattr(us, "notify_about_schedule_update", fake_notify)

    for _ in range(2):
        report = us.UpdateReport()
        await us._process_link(
            link,
            report,
            bot=SimpleNamespace(),
            faculty="permskaya",
            notify_users=True,
        )
        assert report.errors == []

    # Первый раз — одно уведомление, второй раз содержимое не изменилось.
    assert calls == [date(2026, 12, 11)]


@pytest.mark.anyio
async def test_notification_uses_lesson_date_not_link_date(monkeypatch, tmp_path):
    db.init_db("sqlite:///:memory:")
    day_in_file = date(2026, 12, 12)
    link = _link(date(2026, 12, 11), title="Файл с двумя днями")
    path = tmp_path / "changes.xlsx"
    path.write_bytes(b"fake")

    async def fake_download(url, dest_dir, file_name, **kwargs):
        assert kwargs.get("replace_existing") is True
        return DownloadResult(
            path=path,
            size=4,
            sha256="hash-two-days",
            sheet_names=[],
        )

    calls: list[tuple[date, list[str]]] = []

    async def fake_notify(bot, *, schedule_date, groups, title, is_new=False):
        calls.append((schedule_date, groups))
        return len(groups)

    monkeypatch.setattr(us, "download_excel", fake_download)
    monkeypatch.setattr(
        us,
        "parse_excel_file",
        lambda file_path, default_date=None: [
            _schedule("ТД-24-9", date(2026, 12, 11)),
            _schedule("ТД-24-9", day_in_file),
        ],
    )
    monkeypatch.setattr(us, "notify_about_schedule_update", fake_notify)

    report = us.UpdateReport()
    await us._process_link(
        link,
        report,
        bot=SimpleNamespace(),
        faculty="permskaya",
        notify_users=True,
    )

    assert report.errors == []
    assert [item[0] for item in calls] == [
        date(2026, 12, 11),
        date(2026, 12, 12),
    ]
