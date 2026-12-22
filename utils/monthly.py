"""Monthly counters in Korea time. No message bodies or audio URLs are copied."""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

KST = timezone(timedelta(hours=9))
log = logging.getLogger(__name__)


def month_start(now=None):
    return (now or datetime.now(KST)).astimezone(KST).replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def previous(start):
    return month_start(start - timedelta(days=1))


def month_key(start):
    return start.strftime("%Y%m")


def bounds(start):
    end = month_start(start + timedelta(days=32))
    return tuple(t.astimezone(timezone.utc).isoformat() for t in (start, end))


def key(guild_id, user_id=None):
    return f"monthly_{guild_id}_{user_id or 0}"


def increment(stats, field):
    stats[field] = stats.get(field, 0) + 1


async def record_event(storage, guild_id, user_id, mode, *, speed=0, title=None, now=None):
    start = month_start(now)
    month = month_key(start)
    for scope in ([None, user_id] if user_id else [None]):
        try:
            async with storage.edit_record(key(guild_id, scope)) as months:
                stats = months.setdefault(month, {})
                for old in sorted(months)[:-2]:
                    del months[old]
                increment(stats, mode)
                if mode in ("practice", "race"):
                    stats["best"] = max(stats.get("best", 0), round(speed))
                if scope and title:
                    # Keep titles as values so punctuation never becomes a Mongo key.
                    counts = dict(stats.get("songs", []))
                    name = " ".join(title.split())[:100]
                    if name in counts or len(counts) < 500:
                        increment(counts, name)
                    stats["songs"] = sorted(counts.items(), key=lambda pair: -pair[1])
        except Exception as exc:
            log.warning("월간 기록 실패 guild=%s error=%s", guild_id, type(exc).__name__)
