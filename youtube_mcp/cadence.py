"""Recurring Video Release Cadence Engine for Roshi's YouTube MCP.

Built for multi-channel, multi-episode video rollouts (e.g., KEMPO-100 Showdown,
Roshi's MCPs demos, podcast seasons, or product launches):
  - Generates timezone-aware recurring publish slots (e.g., Tue/Thu 09:30 America/Chicago)
    without colliding across overlapping channel cadences when `avoid_other_cadences=True`.
  - Validates every episode's video file, `<2 MB` thumbnail, 100-char title, 5000-char
    description, chapters, and target `channel_id` + `playlist_id`.
  - Enqueues staged episodes into `scheduled_uploads` strictly behind `dry_run=True`
    preview (`dry_run=False, confirm=True` to commit).
"""

from __future__ import annotations

import datetime as dt
from typing import Any
from zoneinfo import ZoneInfo

from .media import validate_video_package
from .policy import load_policy
from .vault import YouTubeVault

_WEEKDAY_MAP: dict[str, int] = {
    "mon": 0, "monday": 0,
    "tue": 1, "tues": 1, "tuesday": 1,
    "wed": 2, "wednesday": 2,
    "thu": 3, "thur": 3, "thurs": 3, "thursday": 3,
    "fri": 4, "friday": 4,
    "sat": 5, "saturday": 5,
    "sun": 6, "sunday": 6,
}


def parse_weekdays(weekdays: list[str] | str) -> list[int]:
    if isinstance(weekdays, str):
        raw = [p.strip() for p in weekdays.replace(";", ",").split(",") if p.strip()]
    else:
        raw = [str(p).strip() for p in weekdays if str(p).strip()]
    nums: list[int] = []
    for tok in raw:
        key = tok.lower()
        if key not in _WEEKDAY_MAP:
            raise ValueError(f"Unsupported weekday {tok!r}. Use mon, tue, wed, thu, fri, sat, sun.")
        idx = _WEEKDAY_MAP[key]
        if idx not in nums:
            nums.append(idx)
    if not nums:
        raise ValueError("At least one weekday is required.")
    return sorted(nums)


def generate_cadence_slots(
    *,
    count: int,
    weekdays: list[str] | str,
    post_time_local: str = "09:30",
    timezone_name: str = "America/Chicago",
    start_after_iso: str = "",
    avoid_iso_dates: set[str] | None = None,
) -> list[str]:
    """Return `count` ISO-8601 timezone-aware timestamps matching `weekdays` & `post_time_local`."""
    if count <= 0:
        return []
    tz = ZoneInfo(timezone_name)
    allowed_days = set(parse_weekdays(weekdays))
    hh, mm = (int(x) for x in post_time_local.strip().split(":", 1))
    if start_after_iso.strip():
        base = dt.datetime.fromisoformat(start_after_iso.strip().replace("Z", "+00:00"))
        base = base.replace(tzinfo=tz) if base.tzinfo is None else base.astimezone(tz)
    else:
        base = dt.datetime.now(tz)

    avoid = avoid_iso_dates or set()
    slots: list[str] = []
    cursor_date = base.date()
    guard = 0
    while len(slots) < count and guard < 1500:
        guard += 1
        if cursor_date.weekday() in allowed_days:
            cand = dt.datetime(cursor_date.year, cursor_date.month, cursor_date.day, hh, mm, tzinfo=tz)
            if cand > base and cursor_date.isoformat() not in avoid:
                slots.append(cand.isoformat())
        cursor_date += dt.timedelta(days=1)
    return slots


def validate_youtube_cadence_item(item: dict[str, Any]) -> dict[str, Any]:
    return validate_video_package(
        video_path=str(item.get("video_path") or ""),
        title=str(item.get("title") or ""),
        description=str(item.get("description") or ""),
        thumbnail_path=str(item.get("thumbnail_path") or ""),
        tags=list(item.get("tags") or []),
        privacy_status="scheduled",
        publish_at=str(item.get("scheduled_for") or "2030-01-01T00:00:00Z"),
    )


def plan_and_enqueue_cadence(
    vault: YouTubeVault,
    *,
    slug: str,
    start_after_iso: str = "",
    avoid_other_cadences: bool = True,
    dry_run: bool = True,
    confirm: bool = False,
) -> dict[str, Any]:
    """Assign recurring slots to all `staged` episodes in a YouTube cadence series and optionally enqueue them."""
    series = vault.get_cadence_series(slug)
    if not series:
        raise ValueError(f"Cadence series {slug!r} not found.")

    pol = load_policy(vault.config_dir)
    pol.assert_mutation_allowed(
        "enqueue_youtube_cadence",
        surface="uploads",
        dry_run=dry_run,
        confirm=confirm,
        account_id=series.get("account_id") or "",
        channel_id=series.get("channel_id") or "",
    )

    items = vault.list_cadence_items(series["cadence_id"])
    staged = [it for it in items if it.get("status") in ("staged", "draft")]
    if not staged:
        return {"status": "no_staged_items", "cadence": series, "total_items": len(items), "planned": []}

    occupied_dates = {
        str(it.get("scheduled_for") or "")[:10]
        for it in items
        if it.get("status") in ("scheduled", "published") and it.get("scheduled_for")
    }
    if avoid_other_cadences:
        for su in vault.list_scheduled_uploads(channel_id=series.get("channel_id") or None, status="scheduled", limit=500):
            if su.get("schedule_at"):
                occupied_dates.add(str(su["schedule_at"])[:10])

    slots = generate_cadence_slots(
        count=len(staged),
        weekdays=series.get("weekdays") or ["tue", "thu"],
        post_time_local=series.get("post_time_local") or "09:30",
        timezone_name=series.get("timezone") or "America/Chicago",
        start_after_iso=start_after_iso,
        avoid_iso_dates=occupied_dates,
    )

    planned: list[dict[str, Any]] = []
    for it, slot in zip(staged, slots):
        check = validate_youtube_cadence_item({**it, "scheduled_for": slot})
        entry = {
            "episode_index": it["episode_index"],
            "episode_key": it["episode_key"],
            "title": it["title"],
            "channel_id": series.get("channel_id") or "",
            "playlist_id": it.get("playlist_id") or series.get("playlist_id") or "",
            "scheduled_for": slot,
            "video_path": it.get("video_path") or "",
            "thumbnail_path": it.get("thumbnail_path") or "",
            "validation": check,
        }
        if not dry_run:
            sch = vault.save_scheduled_upload(
                title=it["title"],
                description=it.get("description") or "",
                video_path=it.get("video_path") or "",
                thumbnail_path=it.get("thumbnail_path") or "",
                playlist_id=entry["playlist_id"],
                tags=it.get("tags") or [],
                privacy_status=series.get("privacy_status") or "public",
                schedule_at=slot,
                transport=series.get("transport") or "auto",
                account_id=series.get("account_id") or "",
                channel_id=series.get("channel_id") or "",
                cadence_id=series["cadence_id"],
                episode_key=it["episode_key"],
            )
            vault.upsert_cadence_item(
                cadence_id=series["cadence_id"],
                episode_index=it["episode_index"],
                episode_key=it["episode_key"],
                title=it["title"],
                description=it.get("description") or "",
                video_path=it.get("video_path") or "",
                thumbnail_path=it.get("thumbnail_path") or "",
                tags=it.get("tags") or [],
                playlist_id=entry["playlist_id"],
                reference_url=it.get("reference_url") or "",
                scheduled_for=slot,
                schedule_id=sch["schedule_id"],
                status="scheduled",
            )
            entry["schedule_id"] = sch["schedule_id"]
        planned.append(entry)

    return {
        "status": "dry_run_plan" if dry_run else "enqueued",
        "cadence": series,
        "count": len(planned),
        "planned": planned,
    }
