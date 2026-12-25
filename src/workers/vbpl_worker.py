"""Scheduled & one-shot VBPL auto-update worker.

Usage (EC2 daily cron):
  VBPL_DAILY_SYNC=true VBPL_AUTO_INGEST_BHYT=true VBPL_WORKER_ONCE=true VBPL_WORKER_DRAIN=true \
    python -m src.workers.vbpl_worker
"""
from __future__ import annotations

import asyncio
import logging
import os

from sqlalchemy import text

from src.db.session import dispose_database, session_scope
from src.services.vbpl_jobs import VbplJobService
from src.services.vbpl_sync import VbplSyncService

logger = logging.getLogger(__name__)


async def run_daily_sync() -> dict:
    if os.getenv("VBPL_AUTO_INGEST_BHYT", "false").casefold() == "true":
        result = await VbplJobService.auto_update_bhyt(requested_by="daily-cron", trigger="daily")
        logger.info("VBPL daily auto-update result: %s", result)
        return result
    result = await VbplSyncService.sync_latest()
    logger.info("VBPL daily sync result: %s", result)
    return result


async def claim_job() -> str | None:
    async with session_scope() as session:
        job_id = await session.scalar(
            text(
                """
                SELECT job_id::text
                FROM public.vbpl_ingest_jobs
                WHERE status = 'queued'
                   OR (status = 'running' AND lease_until IS NOT NULL AND lease_until < now())
                ORDER BY created_at
                FOR UPDATE SKIP LOCKED
                LIMIT 1
                """
            )
        )
        await session.commit()
        return str(job_id) if job_id else None


async def run_once() -> bool:
    job_id = await claim_job()
    if job_id:
        await VbplJobService.process_job(job_id)
        return True
    return False


async def drain_queue() -> int:
    processed = 0
    while await run_once():
        processed += 1
    return processed


async def run_forever() -> None:
    interval = max(1.0, float(os.getenv("VBPL_WORKER_POLL_SECONDS", "5")))
    while True:
        try:
            processed = await run_once()
            if not processed:
                await asyncio.sleep(interval)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("VBPL worker iteration failed")
            await asyncio.sleep(interval)


async def main() -> None:
    try:
        if os.getenv("VBPL_DAILY_SYNC", "false").casefold() == "true":
            await run_daily_sync()
        if os.getenv("VBPL_WORKER_ONCE", "false").casefold() == "true":
            if os.getenv("VBPL_WORKER_DRAIN", "false").casefold() == "true":
                await drain_queue()
            else:
                await run_once()
        else:
            await run_forever()
    finally:
        await dispose_database()


if __name__ == "__main__":
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
    asyncio.run(main())
