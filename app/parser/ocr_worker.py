"""Дочерний процесс OCR: читает PDF и печатает расписание в JSON.

Запускается только из app.parser.ocr_process. Логи идут в stderr, JSON —
в stdout, чтобы родитель мог разобрать ответ.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from datetime import date


def _limit_memory() -> int | None:
    """Ограничивает адресное пространство процесса (только Unix)."""
    raw = os.getenv("OCR_MEMORY_LIMIT_MB", "600").strip()
    try:
        limit = int(raw) if raw else 0
    except ValueError:
        limit = 600
    if limit <= 0:
        return None
    try:
        import resource

        bytes_limit = limit * 1024 * 1024
        resource.setrlimit(resource.RLIMIT_AS, (bytes_limit, bytes_limit))
    except Exception:
        return None
    return limit


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--pdf", required=True)
    parser.add_argument("--groups", default="[]")
    parser.add_argument("--date", default="")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.WARNING,
        stream=sys.stderr,
        format="%(levelname)s | %(name)s | %(message)s",
    )
    _limit_memory()

    from app.parser.ocr_process import schedules_to_payload
    from app.parser.pdf_ocr import parse_scanned_pdf
    from app.services.runtime_stats import peak_rss_mb

    groups = json.loads(args.groups) if args.groups else []
    default_date = date.fromisoformat(args.date) if args.date else None

    try:
        schedules = parse_scanned_pdf(
            args.pdf,
            default_groups=groups or None,
            default_date=default_date,
        )
    except Exception as exc:  # noqa: BLE001 — процесс обязан вернуть код ошибки
        print(f"OCR worker error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2

    payload = {
        "schedules": schedules_to_payload(schedules),
        "peak_rss_mb": peak_rss_mb(),
    }
    print(json.dumps(payload, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
