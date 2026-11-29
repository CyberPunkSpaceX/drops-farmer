"""Small helpers that every other module leans on, like a tired intern."""

from __future__ import annotations

import asyncio
import logging
import random
import re
from datetime import datetime, timezone
from typing import Any, Iterable, Iterator, TypeVar

T = TypeVar("T")

log = logging.getLogger("dropsfarmer")

FAR_FUTURE = datetime(9999, 1, 1, tzinfo=timezone.utc)
FAR_PAST = datetime(1970, 1, 1, tzinfo=timezone.utc)


def now() -> datetime:
    return datetime.now(timezone.utc)


def parse_time(value: Any, default: datetime | None = None) -> datetime:
    """Parse the ISO-ish timestamps both platforms throw at us."""
    if value is None or value == "":
        return default if default is not None else FAR_PAST
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value, tz=timezone.utc)
    text = str(value).strip().replace("Z", "+00:00")
    # Python's fromisoformat dislikes >6 fractional digits (Twitch loves 9)
    text = re.sub(r"(\.\d{6})\d+", r"\1", text)
    if " " in text and "T" not in text:
        text = text.replace(" ", "T", 1)
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return default if default is not None else FAR_PAST
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def slugify(name: str) -> str:
    """Same rules Twitch uses for directory slugs."""
    text = re.sub(r"'", "", name.lower())
    text = re.sub(r"\W+", "-", text)
    return re.sub(r"-{2,}", "-", text.strip("-"))


def chunked(items: Iterable[T], size: int) -> Iterator[list[T]]:
    batch: list[T] = []
    for item in items:
        batch.append(item)
        if len(batch) >= size:
            yield batch
            batch = []
    if batch:
        yield batch


def fmt_minutes(minutes: float) -> str:
    minutes = max(0, int(round(minutes)))
    hours, mins = divmod(minutes, 60)
    return f"{hours}h{mins:02d}m" if hours else f"{mins}m"


def jitter(seconds: float, spread: float = 0.15) -> float:
    return max(1.0, seconds * random.uniform(1 - spread, 1 + spread))


async def sleep_or_stop(seconds: float, stop: asyncio.Event) -> bool:
    """Sleep, but wake up early if asked to stop. Returns True if stopping."""
    try:
        await asyncio.wait_for(stop.wait(), timeout=seconds)
        return True
    except asyncio.TimeoutError:
        return False


def dig(data: Any, *path: Any, default: Any = None) -> Any:
    """Safely walk nested dicts/lists: dig(d, "data", "user", 0, "id")."""
    cur = data
    for key in path:
        if isinstance(cur, dict):
            cur = cur.get(key)
        elif isinstance(cur, list) and isinstance(key, int) and -len(cur) <= key < len(cur):
            cur = cur[key]
        else:
            return default
        if cur is None:
            return default
    return cur


def deep_merge(primary: dict, secondary: dict) -> dict:
    """Merge two dicts; values from `primary` win, nested dicts merge recursively."""
    out = dict(secondary)
    for key, value in primary.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = deep_merge(value, out[key])
        elif isinstance(value, list) and isinstance(out.get(key), list) and value and isinstance(value[0], dict) and "id" in value[0]:
            # merge lists of objects by id (used for timeBasedDrops)
            by_id = {item.get("id"): item for item in out[key] if isinstance(item, dict)}
            merged = []
            seen = set()
            for item in value:
                other = by_id.get(item.get("id"))
                merged.append(deep_merge(item, other) if isinstance(other, dict) else item)
                seen.add(item.get("id"))
            merged.extend(item for item in out[key] if isinstance(item, dict) and item.get("id") not in seen)
            out[key] = merged
        elif value is not None or key not in out:
            out[key] = value
    return out
