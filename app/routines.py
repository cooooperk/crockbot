"""Run saved prompts on a clock, one worker task at a time."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from app.orchestrator import run_saved_task
from app.store import Store, title_from

log = logging.getLogger("crockbot")


def clock_zone(name: str):
    cleaned = (name or "").strip()
    if cleaned.upper() == "UTC":
        return timezone.utc
    if cleaned:
        try:
            return ZoneInfo(cleaned)
        except Exception:
            pass
    return datetime.now().astimezone().tzinfo


def next_occurrence(hour: int, minute: int, days: str, tzname: str, after: datetime | None = None) -> str:
    zone = clock_zone(tzname)
    moment = after or datetime.now(timezone.utc)
    local = moment.astimezone(zone)
    allowed = {char for char in days if char in "0123456"} or set("0123456")
    for offset in range(8):
        day = local + timedelta(days=offset)
        if str(day.weekday()) not in allowed:
            continue
        slot = day.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if slot > local:
            return slot.astimezone(timezone.utc).isoformat(timespec="seconds")
    fallback = (local + timedelta(days=1)).replace(hour=hour, minute=minute, second=0, microsecond=0)
    return fallback.astimezone(timezone.utc).isoformat(timespec="seconds")


async def routine_loop(app, stop: asyncio.Event) -> None:
    app.state.store.release_stuck()
    while not stop.is_set():
        try:
            await tick(app)
        except Exception:
            log.exception("routine tick failed")
        try:
            await asyncio.wait_for(stop.wait(), timeout=20)
        except asyncio.TimeoutError:
            pass


async def tick(app) -> None:
    store: Store = app.state.store
    zone = store.profile().get("timezone") or ""
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    store.enqueue_due(now, lambda row: next_occurrence(row["hour"], row["minute"], row["days"], zone))
    if app.state.worker_lock.locked():
        return
    item = store.claim_queue()
    if item is None:
        return
    async with app.state.worker_lock:
        await _run_item(app, item)


async def _run_item(app, item: dict) -> None:
    store: Store = app.state.store
    bot = store.bot(item["botId"])
    if bot is None:
        bot = next((candidate for candidate in store.bots() if candidate["isPrimary"]), None)
    if bot is None:
        store.finish_queue(item["id"], error="No bot is available.")
        return
    try:
        content, error = await run_saved_task(
            app.state.settings, store, app.state.ollama, bot, item["prompt"]
        )
    except Exception as exc:
        log.exception("queued task failed")
        store.finish_queue(item["id"], error=str(exc)[:300])
        return
    if error or not content:
        store.finish_queue(item["id"], error=error or "The worker returned an empty reply.")
        return
    routine = store.routine(item["routineId"]) if item.get("routineId") else None
    title = routine["name"] if routine else title_from(item["prompt"])
    chat = store.create_chat(bot["id"], title)
    store.add_message(chat["id"], "user", item["prompt"], {"steps": [], "seconds": 0})
    store.add_message(
        chat["id"],
        "assistant",
        content,
        {"steps": [{"label": "Ran from the queue", "state": "done"}], "seconds": 1, "goals": []},
    )
    store.finish_queue(item["id"], chat_id=chat["id"])
