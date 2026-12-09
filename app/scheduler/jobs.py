"""Периодическая проверка сайта (APScheduler) и watchdog."""
from __future__ import annotations

import gc
import logging
from datetime import datetime, timedelta

from aiogram import Bot
from apscheduler.schedulers.asyncio import AsyncIOScheduler

from app.config import get_config
from app.services.runtime_stats import rss_label
from app.services.update_service import check_for_updates

logger = logging.getLogger(__name__)

_last_check_started: datetime | None = None
_last_check_finished: datetime | None = None
_last_check_ok: bool | None = None
_last_alert_at: datetime | None = None


def _stale_after_seconds() -> int:
    """Через сколько минут без проверки считать планировщик зависшим."""
    return max(45 * 60, get_config().check_interval_minutes * 3 * 60)


async def check_updates_job(bot: Bot) -> None:
    global _last_check_started, _last_check_finished, _last_check_ok, _last_alert_at

    started = datetime.now()
    _last_check_started = started
    logger.info("CHECK_START rss=%s", rss_label())
    ok = False
    try:
        report = await check_for_updates(bot=bot)
        ok = True
        logger.info(
            "CHECK_END duration=%.1fs links=%s new=%s skipped=%s "
            "errors=%s review=%s rss=%s\n%s",
            (datetime.now() - started).total_seconds(),
            report.links_found,
            len(report.new_files),
            report.skipped,
            len(report.errors),
            len(report.needs_review),
            rss_label(),
            report.summary(),
        )
    except Exception:
        logger.exception("CHECK_FAILED: ошибка в задаче проверки сайта")
    finally:
        _last_check_finished = datetime.now()
        _last_check_ok = ok
        if ok:
            _last_alert_at = None
        gc.collect()
        logger.info(
            "CHECK_MEM duration=%.1fs rss=%s",
            (datetime.now() - started).total_seconds(),
            rss_label(),
        )


async def check_watchdog_job(bot: Bot) -> None:
    """Пишет админам, если проверки сайта давно не завершаются.

    Сам по себе watchdog не перезапускает процесс: он только делает проблему
    видимой в логах и в Telegram, чтобы не проверять панель BotHost вручную.
    """
    global _last_alert_at

    if _last_check_started is None:
        return

    now = datetime.now()
    reference = (
        _last_check_started
        if _last_check_finished is None
        or _last_check_started > _last_check_finished
        else _last_check_finished
    )
    stale_for = (now - reference).total_seconds()
    if stale_for < _stale_after_seconds():
        return
    if _last_alert_at and (now - _last_alert_at).total_seconds() < 3600:
        return

    _last_alert_at = now
    if _last_check_finished is None or _last_check_started > _last_check_finished:
        reason = "проверка сайта не завершилась"
    elif _last_check_ok is False:
        reason = "последняя проверка сайта завершилась ошибкой"
    else:
        reason = "проверки сайта давно не запускались"

    text = (
        "⚠️ <b>Проверка расписания зависла</b>\n\n"
        f"{reason}.\n"
        f"Последняя активность: {reference:%d.%m.%Y %H:%M}\n"
        "Бот может не замечать новые файлы. Проверьте /admin → "
        "«🔄 Проверить сайт сейчас» и логи BotHost."
    )
    logger.error("CHECK_STALE %s (%.0f мин)", text, stale_for / 60)

    config = get_config()
    for admin_id in config.admin_ids:
        try:
            await bot.send_message(
                admin_id, text, disable_web_page_preview=True
            )
        except Exception:
            logger.exception("Не удалось отправить watchdog-алерт %s", admin_id)


async def send_due_broadcasts_job(bot: Bot) -> None:
    """Отправляет отложенные ручные рассылки, время которых наступило."""
    try:
        from datetime import datetime

        from app.database import broadcast_repo
        from app.services.manual_broadcast_service import send_stored_broadcast

        due = broadcast_repo.list_due_scheduled(datetime.now())
        for record in due:
            try:
                result = await send_stored_broadcast(bot, record.id)
                logger.info(
                    "Отложенная рассылка №%s отправлена: %s/%s",
                    record.id,
                    result.sent,
                    result.total,
                )
            except Exception:
                logger.exception("Ошибка отправки отложенной рассылки №%s", record.id)
    except Exception:
        logger.exception("Ошибка задачи отложенных рассылок")


def setup_scheduler(bot: Bot) -> AsyncIOScheduler:
    config = get_config()
    scheduler = AsyncIOScheduler()
    scheduler.add_job(
        check_updates_job,
        trigger="interval",
        minutes=config.check_interval_minutes,
        args=[bot],
        id="check_schedule_site",
        max_instances=1,
        coalesce=True,
        misfire_grace_time=300,
        next_run_time=datetime.now() + timedelta(seconds=15),  # первая проверка сразу
    )
    scheduler.add_job(
        check_watchdog_job,
        trigger="interval",
        minutes=5,
        args=[bot],
        id="check_schedule_watchdog",
        max_instances=1,
        coalesce=True,
        misfire_grace_time=120,
        next_run_time=datetime.now() + timedelta(minutes=1),
    )
    scheduler.add_job(
        send_due_broadcasts_job,
        trigger="interval",
        minutes=1,
        args=[bot],
        id="send_due_broadcasts",
        max_instances=1,
        coalesce=True,
        misfire_grace_time=120,
    )
    logger.info("Планировщик: проверка каждые %s мин.", config.check_interval_minutes)
    return scheduler
