#!/usr/bin/env python3
"""Smoke-check Redis credentials and read/write roundtrip from .env."""

from __future__ import annotations

import asyncio
import json
import os
import time
from pathlib import Path
from urllib.parse import urlparse

from dotenv import load_dotenv


def _mask_redis_url(raw_url: str) -> str:
    parsed = urlparse(raw_url)
    host = parsed.hostname or ""
    port = f":{parsed.port}" if parsed.port else ""
    path = parsed.path or ""
    return f"{parsed.scheme}://{host}{port}{path}"


async def _run_check(url: str, timeout_seconds: float) -> dict[str, object]:
    import redis.asyncio as redis

    started = time.perf_counter()
    client = redis.from_url(
        url,
        decode_responses=True,
        socket_timeout=timeout_seconds,
        socket_connect_timeout=timeout_seconds,
    )
    probe_key = "medipay:verify:smoke"
    try:
        pong = bool(await client.ping())
        await client.set(probe_key, "ok", ex=30)
        read_back = await client.get(probe_key)
        await client.delete(probe_key)
        elapsed_ms = round((time.perf_counter() - started) * 1000, 2)
        return {
            "ok": bool(pong and read_back == "ok"),
            "ping": pong,
            "roundtrip_ok": read_back == "ok",
            "latency_ms": elapsed_ms,
        }
    finally:
        await client.aclose()


def main() -> int:
    root = Path(__file__).resolve().parents[1]
    load_dotenv(root / ".env")
    url = (os.getenv("REDIS_URL") or os.getenv("RATE_LIMIT_REDIS_URL") or "").strip()
    timeout_seconds = float(os.getenv("REDIS_SOCKET_TIMEOUT_SECONDS") or "3.0")
    report: dict[str, object] = {
        "ok": False,
        "has_url": bool(url),
        "target": _mask_redis_url(url) if url else "",
    }
    if not url:
        report["error"] = "Set REDIS_URL (or RATE_LIMIT_REDIS_URL) in .env"
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 1
    try:
        result = asyncio.run(_run_check(url, timeout_seconds))
        report.update(result)
    except Exception as exc:
        report["error"] = f"{type(exc).__name__}: {exc}"
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 1

    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
