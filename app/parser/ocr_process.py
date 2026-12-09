"""Запуск OCR в отдельном процессе.

Сканы заочки — большие изображения (например, 3507x4960). Во время OCR
Pillow/numpy/Tesseract могут поднять RSS на сотни мегабайт, и Python не
всегда возвращает эту память ОС. Если такие сканы обрабатывать в основном
процессе, бот постепенно упирается в лимит BotHost.

Отдельный процесс решает две задачи:
  * после завершения вся его память возвращается ОС;
  * зависший OCR можно убить по таймауту, не блокируя бота.

Включается переменной OCR_SUBPROCESS=1 (ставится в Dockerfile). По умолчанию
выключено, чтобы обычные тесты и локальный запуск не плодили процессы.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
from datetime import date
from pathlib import Path

from app.parser.excel_parser import GroupSchedule, ParsedLesson
from app.parser.pdf_ocr import OcrUnavailable

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_TIMEOUT_SECONDS = 180.0


def ocr_subprocess_enabled() -> bool:
    return os.getenv("OCR_SUBPROCESS", "").strip().lower() in {
        "1", "true", "yes", "on",
    }


def schedules_to_payload(schedules: list[GroupSchedule]) -> list[dict]:
    """Сериализует результат OCR для передачи из дочернего процесса."""
    return [
        {
            "group": item.group,
            "schedule_date": (
                item.schedule_date.isoformat() if item.schedule_date else None
            ),
            "course": item.course,
            "lessons": [lesson.to_dict() for lesson in item.lessons],
        }
        for item in schedules
    ]


def schedules_from_payload(payload: list[dict]) -> list[GroupSchedule]:
    """Восстанавливает GroupSchedule/ParsedLesson из JSON воркера."""
    result: list[GroupSchedule] = []
    for item in payload:
        raw_date = item.get("schedule_date")
        schedule_date = date.fromisoformat(raw_date) if raw_date else None
        lessons = [
            ParsedLesson(
                number=int(raw.get("number") or 0),
                subject=raw.get("subject"),
                teacher=raw.get("teacher"),
                room=raw.get("room"),
                notes=raw.get("notes"),
                start_time=raw.get("start_time"),
                end_time=raw.get("end_time"),
            )
            for raw in item.get("lessons") or []
        ]
        result.append(
            GroupSchedule(
                group=str(item.get("group") or ""),
                schedule_date=schedule_date,
                course=item.get("course"),
                lessons=lessons,
            )
        )
    return result


def _worker_command(
    path: str | Path,
    default_groups: list[str] | None,
    default_date: date | None,
) -> list[str]:
    return [
        sys.executable,
        "-m",
        "app.parser.ocr_worker",
        "--pdf",
        str(Path(path).resolve()),
        "--groups",
        json.dumps(list(default_groups or []), ensure_ascii=False),
        "--date",
        default_date.isoformat() if default_date else "",
    ]


def _parse_stdout(raw: bytes) -> dict:
    text = raw.decode("utf-8", errors="replace").strip()
    if not text:
        raise OcrUnavailable("OCR-процесс ничего не вернул")
    # На случай, если какая-то библиотека что-то напечатала в stdout:
    # JSON — последняя непустая строка.
    line = next(
        (item for item in reversed(text.splitlines()) if item.strip().startswith("{")),
        "",
    )
    if not line:
        raise OcrUnavailable(f"OCR-процесс вернул не JSON: {text[-300:]}")
    try:
        data = json.loads(line)
    except json.JSONDecodeError as exc:
        raise OcrUnavailable(f"OCR-процесс вернул битый JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise OcrUnavailable("OCR-процесс вернул JSON не того формата")
    return data


async def parse_scanned_pdf_subprocess(
    path: str | Path,
    *,
    default_groups: list[str] | None = None,
    default_date: date | None = None,
    timeout: float | None = None,
) -> list[GroupSchedule]:
    """Запускает OCR в дочернем процессе и возвращает расписание."""
    raw_timeout = os.getenv("OCR_TIMEOUT_SECONDS", "").strip()
    if timeout is None:
        try:
            timeout = float(raw_timeout) if raw_timeout else DEFAULT_TIMEOUT_SECONDS
        except ValueError:
            timeout = DEFAULT_TIMEOUT_SECONDS

    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    old_path = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = (
        f"{PROJECT_ROOT}{os.pathsep}{old_path}" if old_path else str(PROJECT_ROOT)
    )

    command = _worker_command(path, default_groups, default_date)
    logger.info(
        "OCR: запускаю отдельный процесс (таймаут %.0f с, лимит %s МБ)",
        timeout,
        os.getenv("OCR_MEMORY_LIMIT_MB", "600"),
    )
    try:
        process = await asyncio.create_subprocess_exec(
            *command,
            cwd=str(PROJECT_ROOT),
            env=env,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except OSError as exc:
        raise OcrUnavailable(f"Не удалось запустить OCR-процесс: {exc}") from exc

    try:
        stdout, stderr = await asyncio.wait_for(
            process.communicate(), timeout=timeout
        )
    except asyncio.TimeoutError as exc:
        process.kill()
        await process.communicate()
        raise OcrUnavailable(
            f"OCR не уложился в {timeout:.0f} с и был остановлен"
        ) from exc

    if process.returncode != 0:
        detail = stderr.decode("utf-8", errors="replace").strip()[-500:]
        raise OcrUnavailable(
            f"OCR-процесс завершился с кодом {process.returncode}: {detail}"
        )

    data = _parse_stdout(stdout)
    peak = data.get("peak_rss_mb")
    if peak is not None:
        logger.info("OCR: пиковая память дочернего процесса — %s МБ", peak)
    return schedules_from_payload(data.get("schedules") or [])
