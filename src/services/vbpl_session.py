"""Pure-HTTPX client for VBPL's two public endpoints (zero Playwright required).

1. Discovery / search API: POST https://vbpl.vn/ with Next.js Server Action hash
   (`getAllDocuments`) discovered dynamically from `/_next/static/chunks/*.js`.
2. Detail & relationships API: GET https://vbpl-bientap-gateway.moj.gov.vn/api/qtdc/public/doc/{doc_id}.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from pathlib import Path
from typing import Any

import httpx

from src.services.vbpl_cache import VbplCache

logger = logging.getLogger(__name__)

# Note: keep this exact short UA string — full Chrome/... strings trigger VBPL WAF 403.
_USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
_VBPL_HOME = "https://vbpl.vn/"
_VBPL_GATEWAY = "https://vbpl-bientap-gateway.moj.gov.vn/api/qtdc/public/doc"
_CHUNK_PATTERN = re.compile(r'/_next/static/chunks/[^"\'\s\\]+\.js')
_ACTION_PATTERN = re.compile(
    r'createServerReference\)\("([0-9a-f]{40,42})"[^)]*"getAllDocuments"'
)
CACHE_FILE = Path("/tmp/vbpl_session_cache.json")
SESSION_LOCK = "vbpl:session:refresh"


class VbplSessionError(Exception):
    """Raised when VBPL session cookies or Next-Action hash are missing/stale."""


def extract_get_all_documents_action(js_text: str) -> str:
    """Return the 40-42 hex Next-Action ID for `getAllDocuments`, or empty string."""
    match = _ACTION_PATTERN.search(js_text)
    return match.group(1) if match else ""


def parse_rsc_items(rsc_text: str) -> list[dict[str, Any]]:
    """Extract the `items` array from a Next.js RSC flight response."""
    def _find_items(node: Any) -> list[dict[str, Any]]:
        if isinstance(node, dict):
            items = node.get("items")
            if isinstance(items, list):
                return [item for item in items if isinstance(item, dict)]
            for value in node.values():
                found = _find_items(value)
                if found:
                    return found
        elif isinstance(node, list):
            for entry in node:
                found = _find_items(entry)
                if found:
                    return found
        return []

    for line in rsc_text.splitlines():
        if not re.match(r"^\d+:", line):
            continue
        content = line.split(":", 1)[1]
        try:
            parsed = json.loads(content)
        except (json.JSONDecodeError, ValueError):
            continue
        items = _find_items(parsed)
        if items:
            return items
        if isinstance(parsed, dict) and isinstance(parsed.get("items"), list):
            return []
    raise VbplSessionError("Could not parse items from VBPL RSC response")


def _normalize_references(raw_refs: Any) -> list[dict[str, Any]]:
    """Normalize references from both `references` and `documentRelatedList`."""
    normalized: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    for ref in raw_refs or []:
        if not isinstance(ref, dict):
            continue
        target = ref.get("targetDocument") or ref.get("relatedDocument") or ref
        if not isinstance(target, dict):
            target = {}
        target_id = str(target.get("id") or ref.get("targetId") or "").strip()
        if not target_id:
            continue
        reference_id = str(ref.get("id") or ref.get("referenceId") or "").strip()
        raw_type = ref.get("referenceType")
        if raw_type is None:
            raw_type = ref.get("relationType") or ref.get("type")
        type_json = json.dumps(
            raw_type,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        dedupe_key = (target_id, reference_id, type_json)
        if dedupe_key in seen:
            continue
        seen.add(dedupe_key)
        normalized.append(
            {
                "reference_id": reference_id,
                "reference_type": raw_type,
                "reference_type_json": type_json,
                "reference_type_name": str(ref.get("referenceTypeName") or ref.get("relationName") or ""),
                "reference_provisions": ref.get("referenceProvisions") or [],
                "target_id": target_id,
                "target_doc_num": str(target.get("docNum") or ""),
                "target_title": str(target.get("title") or ""),
                "target_issue_date": str(target.get("issueDate") or ""),
                "target_status": target.get("status", ""),
            }
        )
    return normalized


class VbplSessionManager:
    """Manages cached VBPL session cookies and dynamic Next-Action hash via HTTPX."""

    @classmethod
    def _load_cache_file(cls) -> dict[str, Any]:
        if CACHE_FILE.exists():
            try:
                return json.loads(CACHE_FILE.read_text(encoding="utf-8"))
            except Exception:
                pass
        return {}

    @classmethod
    def _save_cache_file(cls, data: dict[str, Any]) -> None:
        try:
            CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
            CACHE_FILE.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass

    @classmethod
    async def _load_session(cls) -> dict[str, Any]:
        return await VbplCache.get_session() or cls._load_cache_file()

    @classmethod
    async def _save_session(cls, data: dict[str, Any]) -> None:
        if VbplCache.configured():
            await VbplCache.set_session(data)
        else:
            cls._save_cache_file(data)

    @classmethod
    async def refresh_session(cls) -> dict[str, Any]:
        async with VbplCache.lock(SESSION_LOCK, 120) as acquired:
            if not acquired:
                existing = await cls._load_session()
                if existing.get("next_action"):
                    return existing
            return await cls._refresh_session_locked()

    @classmethod
    async def _refresh_session_locked(cls) -> dict[str, Any]:
        headers = {"User-Agent": _USER_AGENT}
        async with httpx.AsyncClient(timeout=25.0, follow_redirects=True, headers=headers) as client:
            home = await client.get(_VBPL_HOME)
            if home.status_code != 200:
                raise VbplSessionError(f"VBPL home returned HTTP {home.status_code}")

            cookies = dict(home.cookies)
            script_paths = sorted(set(_CHUNK_PATTERN.findall(home.text)))
            if not script_paths:
                raise VbplSessionError("No Next.js chunk URLs found on VBPL home page")

            semaphore = asyncio.Semaphore(6)
            found_action = ""

            async def scan_chunk(path: str) -> str:
                nonlocal found_action
                if found_action:
                    return found_action
                async with semaphore:
                    if found_action:
                        return found_action
                    try:
                        resp = await client.get(
                            f"https://vbpl.vn{path}",
                            headers={"Referer": _VBPL_HOME, "User-Agent": _USER_AGENT},
                            timeout=15.0,
                        )
                        if resp.status_code != 200:
                            return ""
                        action = extract_get_all_documents_action(resp.text)
                        if action:
                            found_action = action
                        return action
                    except Exception:
                        return ""

            results = await asyncio.gather(*(scan_chunk(path) for path in script_paths))
            action_hash = found_action or next((item for item in results if item), "")
            if not action_hash:
                raise VbplSessionError("Could not locate getAllDocuments Next-Action hash in VBPL chunks")

            session_data = {"cookies": cookies, "next_action": action_hash}
            await cls._save_session(session_data)
            logger.info("Refreshed VBPL session via pure HTTPX (action=%s...)", action_hash[:10])
            return session_data

    @classmethod
    async def fetch_documents(
        cls,
        *,
        keyword: str = "",
        option_doc: str = "",
        is_new: bool = False,
        page_size: int = 15,
        page_number: int = 1,
    ) -> list[dict[str, Any]]:
        session_data = await cls._load_session()
        next_action = str(session_data.get("next_action") or "").strip()
        cookies = session_data.get("cookies") or {}
        if not next_action:
            raise VbplSessionError("Missing cached VBPL Next-Action hash")

        query_obj: dict[str, Any] = {
            "sortDirection": "desc",
            "sortBy": "issueDate",
            "pageSize": max(1, min(int(page_size), 50)),
            "pageNumber": max(1, int(page_number)),
        }
        if keyword.strip():
            query_obj["keyword"] = keyword.strip()
        if option_doc.strip():
            query_obj["optionDoc"] = option_doc.strip()
        if is_new:
            query_obj["isNew"] = True

        headers = {
            "Accept": "text/x-component",
            "Content-Type": "text/plain;charset=UTF-8",
            "Next-Action": next_action,
            "User-Agent": _USER_AGENT,
            "Referer": _VBPL_HOME,
            "Origin": "https://vbpl.vn",
        }
        payload = json.dumps([query_obj], ensure_ascii=False).encode("utf-8")

        async with httpx.AsyncClient(timeout=30.0, follow_redirects=True) as client:
            resp = await client.post(_VBPL_HOME, headers=headers, cookies=cookies, content=payload)
            if resp.status_code in (401, 403, 404):
                raise VbplSessionError(f"HTTP {resp.status_code}")
            resp.raise_for_status()
            return parse_rsc_items(resp.text)

    @classmethod
    async def fetch_with_fallback(
        cls,
        *,
        keyword: str = "",
        option_doc: str = "",
        is_new: bool = False,
        page_size: int = 15,
        page_number: int = 1,
    ) -> list[dict[str, Any]]:
        try:
            return await cls.fetch_documents(
                keyword=keyword,
                option_doc=option_doc,
                is_new=is_new,
                page_size=page_size,
                page_number=page_number,
            )
        except VbplSessionError as error:
            logger.warning("VBPL fetch_documents failed (%s); refreshing session via HTTPX", error)
            await cls.refresh_session()
            return await cls.fetch_documents(
                keyword=keyword,
                option_doc=option_doc,
                is_new=is_new,
                page_size=page_size,
                page_number=page_number,
            )

    @classmethod
    async def fetch_latest_documents(cls) -> list[dict[str, Any]]:
        """Compatibility alias returning the combined BHYT + newest VBPL feed."""
        return await cls.fetch_latest_bundle()

    @classmethod
    async def fetch_latest_bundle(cls, *, per_feed: int = 15) -> list[dict[str, Any]]:
        """Fetch newest BHYT-titled documents and general latest VBPL releases."""
        merged: list[dict[str, Any]] = []
        seen: set[str] = set()
        errors: list[Exception] = []

        feeds = (
            {"keyword": "bảo hiểm y tế", "option_doc": "TITLE", "is_new": False, "page_size": per_feed},
            {"keyword": "", "option_doc": "", "is_new": True, "page_size": per_feed},
        )
        for feed in feeds:
            try:
                items = await cls.fetch_with_fallback(**feed)
            except Exception as error:
                errors.append(error)
                continue
            for item in items:
                doc_id = str(item.get("id") or item.get("docId") or "").strip()
                if doc_id and doc_id not in seen:
                    seen.add(doc_id)
                    merged.append(item)

        if not merged and errors:
            raise errors[0]
        return merged

    @classmethod
    async def fetch_document_detail(cls, doc_id: str) -> dict[str, Any]:
        """Fetch full document HTML, metadata, and merged relationships from MOJ gateway."""
        cleaned_id = str(doc_id).strip()
        if not cleaned_id:
            raise ValueError("doc_id is required")
        async with httpx.AsyncClient(
            timeout=30.0,
            follow_redirects=True,
            headers={"User-Agent": _USER_AGENT},
        ) as client:
            resp = await client.get(f"{_VBPL_GATEWAY}/{cleaned_id}")
            resp.raise_for_status()
            raw = resp.json()
            data = raw.get("data", raw) if isinstance(raw, dict) else {}

        doc_content = data.get("documentContent")
        if isinstance(doc_content, dict):
            content_html = str(doc_content.get("content") or "")
        elif isinstance(doc_content, str):
            content_html = doc_content
        else:
            content_html = ""

        combined_refs = list(data.get("references") or []) + list(data.get("documentRelatedList") or [])
        references = _normalize_references(combined_refs)

        doc_type = data.get("docType") or {}
        eff_status = data.get("effStatus") or {}
        return {
            "id": str(data.get("id") or cleaned_id),
            "title": str(data.get("title") or ""),
            "doc_num": str(data.get("docNum") or ""),
            "doc_type": str(doc_type.get("name") or "") if isinstance(doc_type, dict) else str(doc_type),
            "doc_type_code": str(doc_type.get("code") or "") if isinstance(doc_type, dict) else "",
            "issue_date": str(data.get("issueDate") or ""),
            "effective_from": str(data.get("effFrom") or ""),
            "effective_to": data.get("effTo"),
            "public_date": str(data.get("publicDate") or ""),
            "legal_status": str(eff_status.get("name") or "") if isinstance(eff_status, dict) else str(eff_status),
            "legal_status_code": str(eff_status.get("code") or "") if isinstance(eff_status, dict) else "",
            "issuing_body": str(data.get("agencyName") or ""),
            "content_html": content_html,
            "references": references,
        }

    @classmethod
    async def close(cls) -> None:
        return None


__all__ = [
    "VbplSessionError",
    "VbplSessionManager",
    "extract_get_all_documents_action",
    "parse_rsc_items",
]
