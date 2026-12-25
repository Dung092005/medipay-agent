#!/usr/bin/env python3
"""Vietnam-IP VBPL collector CLI that pushes discovery & full payloads to MediPay API.

Because vbpl.vn and vbpl-bientap-gateway.moj.gov.vn restrict datacenter IPs
outside Vietnam, run this script from a Vietnamese residential/office IP.

Examples:
    python scripts/vbpl_sync_from_vn.py
    python scripts/vbpl_sync_from_vn.py --auto-ingest --limit 3
    python scripts/vbpl_sync_from_vn.py --doc-ids 172377,59e8e870-ff62-11f1-a0d6-492785e78e56
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
import time
from pathlib import Path
from typing import Any

import httpx

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from src.services.vbpl_session import VbplSessionManager
from src.services.vbpl_sync import normalize_item

DEFAULT_API_URL = "https://api.medipay.tech"
TERMINAL_JOB_STATUSES = frozenset({"succeeded", "partial", "failed"})


def _load_dotenv(env_path: Path) -> None:
    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if not key or key in os.environ:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        os.environ[key] = value


def _build_detail_payload(doc_id: str, detail: dict[str, Any]) -> dict[str, Any]:
    return {
        "doc_id": str(detail.get("id") or doc_id).strip(),
        "title": str(detail.get("title") or ""),
        "doc_num": str(detail.get("doc_num") or ""),
        "doc_type": str(detail.get("doc_type") or ""),
        "doc_type_code": str(detail.get("doc_type_code") or ""),
        "issue_date": str(detail.get("issue_date") or ""),
        "effective_from": str(detail.get("effective_from") or ""),
        "effective_to": detail.get("effective_to"),
        "public_date": str(detail.get("public_date") or ""),
        "legal_status": str(detail.get("legal_status") or ""),
        "legal_status_code": str(detail.get("legal_status_code") or ""),
        "issuing_body": str(detail.get("issuing_body") or ""),
        "content_html": str(detail.get("content_html") or ""),
        "references": list(detail.get("references") or []),
    }


async def _poll_job(
    client: httpx.AsyncClient,
    api_url: str,
    headers: dict[str, str],
    job_id: str,
    timeout_seconds: int,
) -> int:
    deadline = time.monotonic() + max(10, timeout_seconds)
    poll_url = f"{api_url}/api/v1/auth/admin/vbpl/jobs/{job_id}"
    while time.monotonic() < deadline:
        resp = await client.get(poll_url, headers=headers, timeout=30.0)
        resp.raise_for_status()
        job = resp.json()
        job_status = str(job.get("status") or "unknown")
        print(
            f"[job {job_id}] status={job_status} "
            f"succeeded={job.get('succeeded_items', 0)}/{job.get('total_items', 0)} "
            f"failed={job.get('failed_items', 0)}"
        )
        for item in job.get("items") or []:
            stage_summary = ", ".join(
                f"{st.get('stage')}={st.get('status')}" for st in (item.get("stages") or [])
            )
            err = f" err={item['error']}" if item.get("error") else ""
            print(
                f"  - doc={item.get('doc_id')} status={item.get('status')} "
                f"chunks={item.get('chunks_count', 0)} [{stage_summary}]{err}"
            )
        if job_status in TERMINAL_JOB_STATUSES:
            return 0 if job_status == "succeeded" else 1
        await asyncio.sleep(5)
    print(f"[job {job_id}] Timed out waiting after {timeout_seconds}s")
    return 1


async def _run(args: argparse.Namespace) -> int:
    _load_dotenv(REPO_ROOT / ".env")
    api_url = (args.api_url or os.getenv("MEDIPAY_API_URL") or DEFAULT_API_URL).rstrip("/")
    sync_token = os.getenv("VBPL_SYNC_TOKEN", "").strip()
    if not sync_token:
        print("ERROR: VBPL_SYNC_TOKEN is missing in environment or local .env", file=sys.stderr)
        return 2

    headers = {
        "X-VBPL-Sync-Token": sync_token,
        "Content-Type": "application/json",
    }
    explicit_doc_ids = [
        item.strip()
        for item in (args.doc_ids or "").split(",")
        if item.strip()
    ]
    limit = max(1, min(int(args.limit), 10))
    per_feed = max(1, min(int(args.per_feed), 50))

    async with httpx.AsyncClient(timeout=60.0) as client:
        discovered_items: list[dict[str, Any]] = []
        if not explicit_doc_ids:
            if args.query:
                query = args.query.strip()
                option_doc = "" if query[0].isdigit() else "TITLE"
                print(f"Fetching VBPL search from Vietnam IP (query={query!r})...")
                raw_items = await VbplSessionManager.fetch_with_fallback(
                    keyword=query,
                    option_doc=option_doc,
                    is_new=False,
                    page_size=per_feed,
                )
            else:
                print(f"Fetching latest VBPL + BHYT feeds from Vietnam IP (per_feed={per_feed})...")
                raw_items = await VbplSessionManager.fetch_latest_bundle(per_feed=per_feed)

            normalized = [
                item
                for raw in raw_items
                if isinstance(raw, dict) and (item := normalize_item(raw))["doc_id"]
            ]
            push_url = f"{api_url}/api/v1/auth/admin/vbpl/discovery/push"
            resp = await client.post(push_url, headers=headers, json={"items": normalized})
            if resp.status_code != 200:
                print(f"ERROR: discovery push failed with HTTP {resp.status_code}: {resp.text[:300]}", file=sys.stderr)
                return 1
            pushed = resp.json()
            discovered_items = list(pushed.get("items") or [])
            bhyt_items = [item for item in discovered_items if item.get("is_health_related")]
            unimported_bhyt = [
                item for item in bhyt_items if item.get("ingestion_status") == "not_imported"
            ]
            print(
                f"Discovery pushed OK: total={len(discovered_items)}, "
                f"bhyt={len(bhyt_items)}, unimported_bhyt={len(unimported_bhyt)}, "
                f"last_synced_at={pushed.get('last_synced_at')}"
            )
            if args.stage_details:
                stage_limit = max(1, min(int(args.stage_limit), 30))
                stage_candidates: list[str] = []
                for item in unimported_bhyt + [
                    row for row in discovered_items if row.get("ingestion_status") == "not_imported"
                ]:
                    doc_id = str(item.get("doc_id") or "").strip()
                    if doc_id and doc_id not in stage_candidates:
                        stage_candidates.append(doc_id)
                    if len(stage_candidates) >= stage_limit:
                        break
                print(f"Staging full details for {len(stage_candidates)} unimported doc(s)...")
                staged_docs: list[dict[str, Any]] = []
                for doc_id in stage_candidates:
                    try:
                        detail = await VbplSessionManager.fetch_document_detail(doc_id)
                    except Exception as exc:
                        print(f"  WARN: failed to fetch {doc_id}: {exc}")
                        continue
                    if not str(detail.get("content_html") or "").strip():
                        print(f"  WARN: skipping {doc_id} (empty content_html)")
                        continue
                    staged_docs.append(_build_detail_payload(doc_id, detail))
                if staged_docs:
                    stage_url = f"{api_url}/api/v1/auth/admin/vbpl/details/stage"
                    stage_resp = await client.post(
                        stage_url,
                        headers=headers,
                        json={"documents": staged_docs},
                        timeout=120.0,
                    )
                    if stage_resp.status_code != 200:
                        print(
                            f"ERROR: detail staging failed with HTTP {stage_resp.status_code}: {stage_resp.text[:300]}",
                            file=sys.stderr,
                        )
                        return 1
                    stage_data = stage_resp.json()
                    print(f"Details staged OK: staged={stage_data.get('staged', 0)}")
                else:
                    print("WARN: no documents with HTML content were staged.")
            if not args.auto_ingest:
                return 0
            target_ids = [str(item["doc_id"]) for item in unimported_bhyt[:limit]]
            if not target_ids:
                print("All discovered BHYT documents are already imported. Up to date.")
                return 0
        else:
            target_ids = explicit_doc_ids[:limit]

        print(f"Fetching full detail from MOJ gateway for {len(target_ids)} doc(s): {', '.join(target_ids)}")
        documents: list[dict[str, Any]] = []
        for doc_id in target_ids:
            detail = await VbplSessionManager.fetch_document_detail(doc_id)
            if not str(detail.get("content_html") or "").strip():
                print(f"  WARN: skipping {doc_id} (empty content_html)")
                continue
            documents.append(_build_detail_payload(doc_id, detail))
            print(
                f"  OK: {doc_id} | {detail.get('doc_num') or '(no doc_num)'} | "
                f"html={len(detail.get('content_html') or '')} chars | refs={len(detail.get('references') or [])}"
            )

        if not documents:
            print("No documents with non-empty HTML content to ingest.")
            return 1

        ingest_url = f"{api_url}/api/v1/auth/admin/vbpl/ingest-payload"
        trigger = "manual" if explicit_doc_ids else "daily"
        resp = await client.post(
            ingest_url,
            headers=headers,
            json={"documents": documents, "trigger": trigger},
            timeout=120.0,
        )
        if resp.status_code not in (200, 202):
            print(f"ERROR: ingest-payload failed with HTTP {resp.status_code}: {resp.text[:300]}", file=sys.stderr)
            return 1
        accepted = resp.json()
        job_id = str(accepted.get("job_id") or "")
        print(f"Ingest job queued: job_id={job_id} status={accepted.get('status')}")
        if not job_id:
            return 1
        return await _poll_job(client, api_url, headers, job_id, args.poll_timeout)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Sync VBPL discovery and full payloads from a Vietnam IP to MediPay API."
    )
    parser.add_argument("--api-url", default="", help=f"MediPay API base URL (default: {DEFAULT_API_URL})")
    parser.add_argument("--query", default="", help="Optional search keyword or doc number")
    parser.add_argument("--per-feed", type=int, default=15, help="Items per discovery feed (default: 15)")
    parser.add_argument(
        "--stage-details",
        action="store_true",
        help="Fetch and stage full HTML/references into API cache so web buttons work from AWS EC2",
    )
    parser.add_argument(
        "--stage-limit",
        type=int,
        default=15,
        help="Max unimported docs to stage with --stage-details (1-30, default: 15)",
    )
    parser.add_argument(
        "--auto-ingest",
        action="store_true",
        help="Fetch full detail and ingest up to --limit unimported BHYT docs",
    )
    parser.add_argument(
        "--doc-ids",
        default="",
        help="Comma-separated VBPL doc IDs to fetch and ingest directly",
    )
    parser.add_argument("--limit", type=int, default=5, help="Max docs to ingest (1-10, default: 5)")
    parser.add_argument("--poll-timeout", type=int, default=300, help="Job poll timeout in seconds")
    args = parser.parse_args()
    return asyncio.run(_run(args))


if __name__ == "__main__":
    raise SystemExit(main())
