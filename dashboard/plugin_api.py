"""Metadata-only usage dashboard API for the Copilot bridge."""

from __future__ import annotations

import importlib.util
import json
import math
import re
import stat
import urllib.request
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from typing import Literal

from fastapi import APIRouter

router = APIRouter()

_PLUGIN_ROOT = Path(__file__).resolve().parent.parent
_BRIDGE_PROCESS = None
_EVENTS_CACHE = None


def _bridge_process():
    global _BRIDGE_PROCESS
    if _BRIDGE_PROCESS is None:
        path = _PLUGIN_ROOT / "bridge_process.py"
        spec = importlib.util.spec_from_file_location("_copilot_bridge_process_dashboard", path)
        if spec is None or spec.loader is None:
            raise ImportError(f"cannot load bridge process helpers from {path}")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _BRIDGE_PROCESS = module
    return _BRIDGE_PROCESS


def _event_time(event: dict) -> datetime | None:
    value = event.get("ts")
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed


def _usage_files():
    """Stat the available JSONL files, counting linked copies only once."""
    seen = set()
    for path in _bridge_process().usage_read_paths():
        try:
            info = path.stat()
        except OSError:
            continue
        identity = (info.st_dev, info.st_ino) if info.st_ino else path
        if stat.S_ISREG(info.st_mode) and identity not in seen:
            seen.add(identity)
            yield path, info


def _usage_events() -> list[dict]:
    global _EVENTS_CACHE
    files = list(_usage_files())
    key = tuple((path, info.st_dev, info.st_ino, info.st_mtime_ns, info.st_size) for path, info in files)
    if _EVENTS_CACHE is not None and _EVENTS_CACHE[0] == key:
        return _EVENTS_CACHE[1]

    events = []
    complete = True
    for path, _ in files:
        try:
            with path.open("r", encoding="utf-8", errors="replace") as stream:
                for line in stream:
                    try:
                        event = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if isinstance(event, dict) and isinstance(event.get("type"), str):
                        events.append(event)
        except OSError:
            complete = False
    if complete:
        _EVENTS_CACHE = (key, events)
    return events


def _number(value, default=0.0) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return number if math.isfinite(number) else default


def _percentile(values: list[float], percentile: float) -> int:
    if not values:
        return 0
    ordered = sorted(values)
    index = max(0, min(len(ordered) - 1, math.ceil(percentile * len(ordered)) - 1))
    return int(round(ordered[index]))


def _cache_ratio(prompt_tokens: float, cached_tokens: float) -> float:
    return cached_tokens / prompt_tokens if prompt_tokens else 0.0


def build_summary(range_name: Literal["today", "7d", "30d", "all"] = "7d") -> dict:
    now = datetime.now().astimezone()
    today = now.date()
    days = {"today": 1, "7d": 7, "30d": 30}.get(range_name)
    start_day = today - timedelta(days=days - 1) if days else None
    start = datetime.combine(start_day, time.min).astimezone() if start_day else None

    selected = []
    for event in _usage_events():
        event_time = _event_time(event)
        if event_time is None:
            continue
        local_time = event_time.astimezone()
        if start is None or local_time >= start:
            selected.append((event, local_time))

    requests = [event for event, _ in selected if event.get("type") == "request"]
    errors = [event for event, _ in selected if event.get("type") == "error"]
    prompt_tokens = sum(_number(event.get("prompt_tokens")) for event in requests)
    completion_tokens = sum(_number(event.get("completion_tokens")) for event in requests)
    cached_tokens = sum(_number(event.get("cached_tokens")) for event in requests)
    ai_units = sum(_number(event.get("ai_units")) for event in requests)
    durations = [_number(event.get("duration_ms")) for event in requests]
    totals = {
        "requests": len(requests),
        "errors": len(errors),
        "ai_units": ai_units,
        "usd": ai_units * 0.01,
        "prompt_tokens": int(prompt_tokens),
        "completion_tokens": int(completion_tokens),
        "cached_tokens": int(cached_tokens),
        "cache_hit_ratio": _cache_ratio(prompt_tokens, cached_tokens),
        "p50_ms": _percentile(durations, 0.50),
        "p95_ms": _percentile(durations, 0.95),
        "session_breaks": sum(event.get("type") == "session_break" for event, _ in selected),
        "compactions": sum(event.get("type") == "compaction" for event, _ in selected),
        "content_filters": sum(bool(event.get("content_filter")) for event in requests),
    }

    by_model = {}
    for event in requests:
        model = event.get("model") or event.get("actual_model") or "unknown"
        row = by_model.setdefault(model, {
            "model": model, "requests": 0, "ai_units": 0.0, "prompt_tokens": 0.0,
            "completion_tokens": 0.0, "cached_tokens": 0.0, "durations": [],
        })
        row["requests"] += 1
        row["ai_units"] += _number(event.get("ai_units"))
        row["prompt_tokens"] += _number(event.get("prompt_tokens"))
        row["completion_tokens"] += _number(event.get("completion_tokens"))
        row["cached_tokens"] += _number(event.get("cached_tokens"))
        row["durations"].append(_number(event.get("duration_ms")))
    models = []
    for row in by_model.values():
        models.append({
            "model": row["model"],
            "requests": row["requests"],
            "ai_units": row["ai_units"],
            "usd": row["ai_units"] * 0.01,
            "prompt_tokens": int(row["prompt_tokens"]),
            "completion_tokens": int(row["completion_tokens"]),
            "cache_hit_ratio": _cache_ratio(row["prompt_tokens"], row["cached_tokens"]),
            "p50_ms": _percentile(row["durations"], 0.50),
            "p95_ms": _percentile(row["durations"], 0.95),
        })
    models.sort(key=lambda row: row["usd"], reverse=True)

    if range_name == "all":
        start_day = min((local_time.date() for _, local_time in selected), default=today)
    days_to_show = (today - start_day).days + 1
    by_day_map = {
        (start_day + timedelta(days=index)).isoformat(): {"date": (start_day + timedelta(days=index)).isoformat(),
                                                          "requests": 0, "ai_units": 0.0, "usd": 0.0}
        for index in range(max(days_to_show, 1))
    }
    for event, local_time in selected:
        if event.get("type") != "request":
            continue
        day = by_day_map.get(local_time.date().isoformat())
        if day is not None:
            day["requests"] += 1
            day["ai_units"] += _number(event.get("ai_units"))
            day["usd"] = day["ai_units"] * 0.01

    break_counts = {}
    error_counts = {}
    for event, _ in selected:
        if event.get("type") == "session_break":
            reason = str(event.get("reason") or "unknown")
            break_counts[reason] = break_counts.get(reason, 0) + 1
        elif event.get("type") == "error":
            code = str(event.get("code") or event.get("message") or "unknown")
            error_counts[code] = error_counts.get(code, 0) + 1

    return {
        "totals": totals,
        "by_model": models,
        "by_day": list(by_day_map.values()),
        "break_reasons": [{"reason": reason, "count": count}
                          for reason, count in sorted(break_counts.items(), key=lambda item: (-item[1], item[0]))[:8]],
        "errors": [{"code": code, "count": count}
                   for code, count in sorted(error_counts.items(), key=lambda item: (-item[1], item[0]))[:8]],
    }


@router.get("/summary")
async def summary(range: Literal["today", "7d", "30d", "all"] = "7d"):
    return build_summary(range)


@router.get("/recent")
async def recent(limit: int = 50):
    events = [event for event in _usage_events() if event.get("type") in ("request", "error")]
    events.sort(key=lambda event: _event_time(event) or datetime.min.replace(tzinfo=timezone.utc), reverse=True)
    return events[:max(1, min(500, limit))]


def _plugin_version() -> str | None:
    try:
        text = (_PLUGIN_ROOT / "plugin.yaml").read_text(encoding="utf-8")
    except Exception:
        return None
    match = re.search(r"^version:\s*['\"]?([^'\"\s]+)", text, re.MULTILINE)
    return match.group(1) if match else None


@router.get("/status")
async def status():
    path = _bridge_process().usage_path()
    files = list(_usage_files())
    result = {
        "running": False,
        "bridge_version": None,
        "plugin_version": _plugin_version(),
        "sessions": [],
        "usage_file": str(path),
        "usage_file_exists": bool(files),
        "usage_file_bytes": sum(info.st_size for _, info in files),
        "usage_files": [str(file) for file, _ in files],
    }
    try:
        bridge = _bridge_process()
        request = urllib.request.Request(
            bridge.base_url().rstrip("/") + "/sessions",
            headers={"Authorization": f"Bearer {bridge.api_key()}"},
        )
        with urllib.request.urlopen(request, timeout=2) as response:
            payload = json.load(response)
        if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
            return result
        now = datetime.now(timezone.utc)
        sessions = []
        for item in payload["data"]:
            usage = item.get("usage") or {}
            context = item.get("context") or {}
            last_used = _event_time({"ts": item.get("last_used")})
            sessions.append({
                "model": item.get("model"),
                "session_key": item.get("session_key"),
                "requests": int(_number(usage.get("requests"))),
                "ai_units": _number(usage.get("ai_units")),
                "idle_s": max(0, int((now - last_used).total_seconds())) if last_used else 0,
                "context_percent": _number(context.get("percent")),
            })
        result.update(running=True, bridge_version=payload.get("bridge_version"), sessions=sessions)
    except Exception:
        pass
    return result
