"""Память процесса без внешних зависимостей.

На BotHost (Linux) читаем /proc/self/status. На Windows этих файлов нет,
поэтому функции возвращают None — логи просто покажут ``n/a``.
"""
from __future__ import annotations

from pathlib import Path


def _status_kb(field: str) -> int | None:
    try:
        text = Path("/proc/self/status").read_text(
            encoding="ascii", errors="ignore"
        )
    except OSError:
        return None
    for line in text.splitlines():
        if line.startswith(f"{field}:"):
            try:
                return int(line.split()[1])
            except (IndexError, ValueError):
                return None
    return None


def rss_mb() -> float | None:
    """Текущий RSS процесса в мегабайтах."""
    value = _status_kb("VmRSS")
    return round(value / 1024, 1) if value is not None else None


def peak_rss_mb() -> float | None:
    """Пиковый RSS процесса (VmHWM) в мегабайтах."""
    value = _status_kb("VmHWM")
    return round(value / 1024, 1) if value is not None else None


def rss_label() -> str:
    value = rss_mb()
    return f"{value:.1f}MB" if value is not None else "n/a"
