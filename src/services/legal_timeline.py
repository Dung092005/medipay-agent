"""Public, release-scoped Legal Timeline service.

PostgreSQL metadata in the active release remains authoritative. Neo4j
approved_evidence relationships supply navigation edges only and degrade
gracefully if Neo4j is temporarily unavailable.
"""
from __future__ import annotations

import logging
import re
from collections import deque
from datetime import date, datetime
from typing import Any

from sqlalchemy import text

from src.db.session import session_scope
from src.integrations.neo4j import Neo4jGraphStore
from src.services.knowledge_graph import classify_tier
from src.services.retrieval import normalize_identifier

logger = logging.getLogger(__name__)

_DATE_FORMATS = ("%Y-%m-%d", "%d/%m/%Y", "%Y/%m/%d")
_REL_PREFIX = re.compile(r"^REL_", re.IGNORECASE)

_PUBLIC_RELATION_LABELS = {
    "bai bo": "Bãi bỏ",
    "can cu": "Căn cứ",
    "dan chieu": "Dẫn chiếu",
    "huong dan ap dung": "Hướng dẫn áp dụng",
    "quy dinh chi tiet huong dan thi hanh": "Quy định chi tiết, hướng dẫn thi hành",
    "sua oi bo sung": "Sửa đổi, bổ sung",
    "sua doi bo sung": "Sửa đổi, bổ sung",
    "tam ngung hieu luc": "Tạm ngưng hiệu lực",
    "thay the": "Thay thế",
    "van ban bo sung": "Văn bản bổ sung",
    "van ban duoc hd qd chi tiet": "Văn bản được HD, QĐ chi tiết",
    "van ban hd qd chi tiet": "Văn bản HD, QĐ chi tiết",
    "van ban het hieu luc": "Văn bản quy định hết hiệu lực",
    "van ban lien quan khac": "Văn bản liên quan khác",
    "van ban sua oi": "Văn bản sửa đổi",
    "van ban sua doi": "Văn bản sửa đổi",
}


def parse_legal_date(value: object) -> date | None:
    """Parse bounded ISO or Vietnamese DD/MM/YYYY legal dates."""
    raw = str(value or "").strip()
    if not raw:
        return None
    head = raw[:10]
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(head, fmt).date()
        except ValueError:
            continue
    return None


def compute_state_at_date(
    effective_from: str,
    effective_to: str,
    legal_status: str,
    as_of: date,
) -> str:
    """Return a deterministic temporal validity state at the requested date."""
    ef = parse_legal_date(effective_from)
    et = parse_legal_date(effective_to)
    if ef and as_of < ef:
        return "not_yet_effective"
    if et and as_of > et:
        return "expired"
    if ef:
        return "effective"

    status_lower = (legal_status or "").strip().casefold()
    if "hết hiệu lực" in status_lower:
        return "expired"
    if "chưa có hiệu lực" in status_lower:
        return "not_yet_effective"
    if "còn hiệu lực" in status_lower:
        return "effective"
    return "unknown"


def normalize_relation_label(raw: object) -> str:
    """Normalize a Neo4j relationship type/label into clean Vietnamese."""
    cleaned = _REL_PREFIX.sub("", str(raw or "Liên quan").strip())
    cleaned = " ".join(cleaned.replace("_", " ").split())[:140] or "Liên quan"
    lookup = re.sub(r"[,/]+", " ", cleaned.casefold())
    lookup = " ".join(lookup.split())
    return _PUBLIC_RELATION_LABELS.get(lookup, cleaned)


def classify_relation(label: str, adverse_flag: bool = False) -> tuple[str, bool]:
    """Classify a legal relationship label into UI category and adverse flag."""
    lower = (label or "").strip().casefold()
    if any(token in lower for token in ("bãi bỏ", "thay thế", "hết hiệu lực", "tạm ngưng")):
        return "repeal", True
    if any(token in lower for token in ("sửa đổi", "bổ sung")):
        return "amend", True
    if any(token in lower for token in ("hướng dẫn", "quy định chi tiết", "thi hành", "được hd", "qđ chi tiết")):
        return "guide", False
    return "reference", bool(adverse_flag)


def _doc_record(row: Any, chunks_map: dict[str, int]) -> dict[str, Any]:
    doc_id = str(row["id"])
    payload = row["payload"] if isinstance(row["payload"], dict) else {}
    meta = payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {}
    so_ky_hieu = str(meta.get("so_ky_hieu") or "").strip()
    doc_type = str(meta.get("loai_van_ban") or meta.get("doc_type") or "").strip()
    issuing_body = str(meta.get("co_quan_ban_hanh") or meta.get("issuing_body") or "").strip()
    pham_vi = str(meta.get("pham_vi") or "").strip()
    province = str(meta.get("province") or "").strip()
    issue_date = str(meta.get("ngay_ban_hanh") or meta.get("issue_date") or "").strip()
    effective_from = str(meta.get("ngay_co_hieu_luc") or meta.get("effective_from") or "").strip()
    effective_to = str(meta.get("ngay_het_hieu_luc") or meta.get("effective_to") or "").strip()
    legal_status = str(meta.get("tinh_trang_hieu_luc") or meta.get("legal_status") or "").strip()
    source_url = str(meta.get("source_url") or "").strip()
    if not source_url and doc_id.isdigit():
        source_url = f"https://vbpl.vn/van-ban/chi-tiet/--{doc_id}"
    return {
        "doc_id": doc_id,
        "so_ky_hieu": so_ky_hieu,
        "title": str(row["title"] or "").strip(),
        "doc_type": doc_type,
        "issuing_body": issuing_body,
        "pham_vi": pham_vi,
        "province": province,
        "issue_date": issue_date,
        "effective_from": effective_from,
        "effective_to": effective_to,
        "legal_status": legal_status,
        "source_url": source_url,
        "tier": classify_tier(doc_type, pham_vi, issuing_body, so_ky_hieu),
        "chunks_count": int(chunks_map.get(doc_id, 0)),
        "degree": 0,
    }


def _is_plausible_edge(edge: dict[str, Any], docs: dict[str, dict[str, Any]]) -> bool:
    """Reject impossible backward-in-time noise edges (e.g., 2014 doc citing 2024 law)."""
    src = edge["source"]
    tgt = edge["target"]
    if src not in docs or tgt not in docs:
        return False

    label_lower = str(edge.get("label") or "").strip().casefold()
    # These parent -> child pointers naturally point from an older law to a newer doc.
    if label_lower in (
        "văn bản hd, qđ chi tiết",
        "văn bản sửa đổi",
        "văn bản bổ sung",
        "văn bản quy định hết hiệu lực",
    ):
        return True

    check_order = edge.get("category") in ("amend", "repeal", "reference") or any(
        token in label_lower for token in ("quy định chi tiết, hướng dẫn thi hành", "văn bản được hd")
    )
    if not check_order:
        return True

    src_date = parse_legal_date(docs[src]["issue_date"]) or parse_legal_date(docs[src]["effective_from"])
    tgt_date = parse_legal_date(docs[tgt]["issue_date"]) or parse_legal_date(docs[tgt]["effective_from"])
    if src_date and tgt_date and (tgt_date - src_date).days > 180:
        return False
    return True


def _relation_description(edge: dict[str, Any], seed_id: str) -> str:
    """Describe how a neighbor relates to the queried document."""
    label = edge["label"]
    lower = label.casefold()
    is_inbound = edge["target"] == seed_id

    # Explicit parent <-> child guiding relation labels in VBPL
    if "văn bản hd, qđ chi tiết" in lower:
        return "Văn bản được hướng dẫn thi hành" if is_inbound else "Hướng dẫn, quy định chi tiết văn bản này"
    if "văn bản được hd, qđ chi tiết" in lower:
        return "Hướng dẫn, quy định chi tiết văn bản này" if is_inbound else "Văn bản được hướng dẫn thi hành"

    if is_inbound:
        if "tạm ngưng" in lower:
            return "Tạm ngưng hiệu lực văn bản này"
        if "bãi bỏ" in lower:
            return "Bãi bỏ văn bản này"
        if "thay thế" in lower:
            return "Thay thế văn bản này"
        if "sửa đổi" in lower or "bổ sung" in lower:
            return "Sửa đổi, bổ sung văn bản này"
        if "hướng dẫn" in lower or "quy định chi tiết" in lower:
            return "Hướng dẫn / quy định chi tiết"
        if "căn cứ" in lower:
            return "Căn cứ vào văn bản này"
        if "dẫn chiếu" in lower:
            return "Dẫn chiếu văn bản này"
        return f"{label} văn bản này"

    if "tạm ngưng" in lower:
        return "Bị văn bản này tạm ngưng"
    if "bãi bỏ" in lower:
        return "Bị văn bản này bãi bỏ"
    if "thay thế" in lower:
        return "Bị văn bản này thay thế"
    if "sửa đổi" in lower or "bổ sung" in lower:
        return "Được văn bản này sửa đổi, bổ sung"
    if "hướng dẫn" in lower or "quy định chi tiết" in lower:
        return "Được hướng dẫn thi hành"
    if "căn cứ" in lower:
        return "Văn bản được căn cứ"
    if "dẫn chiếu" in lower:
        return "Văn bản được dẫn chiếu"
    return label


def _resolve_seed_doc_id(doc_query: str, docs: dict[str, dict[str, Any]]) -> str | None:
    cleaned = (doc_query or "").strip()
    if not cleaned:
        return None
    if cleaned in docs:
        return cleaned

    norm_q = normalize_identifier(cleaned)
    lower_q = cleaned.casefold()
    candidates: list[tuple[tuple[int, int, str], str]] = []

    for doc_id, doc in docs.items():
        skh = doc["so_ky_hieu"]
        norm_skh = normalize_identifier(skh) if skh else ""
        lower_skh = skh.casefold()
        lower_title = doc["title"].casefold()

        if norm_q and norm_skh and norm_q == norm_skh:
            rank = 0
        elif lower_q == lower_skh:
            rank = 1
        elif norm_q and norm_skh and norm_q in norm_skh:
            rank = 2
        elif lower_q in lower_skh:
            rank = 3
        elif lower_q in lower_title:
            rank = 4
        else:
            continue
        eff = parse_legal_date(doc["effective_from"]) or parse_legal_date(doc["issue_date"])
        candidates.append(((rank, -doc["degree"], -(eff.toordinal() if eff else 0)), doc_id))

    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0])
    return candidates[0][1]


def _public_doc_item(
    doc: dict[str, Any],
    *,
    as_of: date,
    is_query: bool = False,
    relation_to_query: str = "",
    relation_category: str = "reference",
    adverse: bool = False,
) -> dict[str, Any]:
    return {
        "doc_id": doc["doc_id"],
        "so_ky_hieu": doc["so_ky_hieu"],
        "title": doc["title"],
        "doc_type": doc["doc_type"],
        "issuing_body": doc["issuing_body"],
        "pham_vi": doc["pham_vi"],
        "province": doc["province"],
        "issue_date": doc["issue_date"],
        "effective_from": doc["effective_from"],
        "effective_to": doc["effective_to"],
        "legal_status": doc["legal_status"],
        "source_url": doc["source_url"],
        "tier": doc["tier"],
        "chunks_count": doc["chunks_count"],
        "degree": doc["degree"],
        "state_at_date": compute_state_at_date(
            doc["effective_from"],
            doc["effective_to"],
            doc["legal_status"],
            as_of,
        ),
        "is_query": is_query,
        "relation_to_query": relation_to_query,
        "relation_category": "self" if is_query else relation_category,
        "adverse": bool(adverse),
    }


def _build_timeline_payload(
    *,
    dataset_id: str,
    seed_id: str,
    docs: dict[str, dict[str, Any]],
    all_edges: list[dict[str, Any]],
    as_of: date,
    hops: int,
    degraded: bool,
) -> dict[str, Any]:
    bounded_hops = max(1, min(int(hops), 2))
    max_docs = 60

    canonical_edges = [
        e for e in all_edges if _is_plausible_edge(e, docs)
    ]
    for doc in docs.values():
        doc["degree"] = 0
    for edge in canonical_edges:
        docs[edge["source"]]["degree"] += 1
        docs[edge["target"]]["degree"] += 1

    adj: dict[str, set[str]] = {}
    for edge in canonical_edges:
        adj.setdefault(edge["source"], set()).add(edge["target"])
        adj.setdefault(edge["target"], set()).add(edge["source"])

    selected_ids: set[str] = {seed_id}
    queue: deque[tuple[str, int]] = deque([(seed_id, 0)])
    while queue and len(selected_ids) < max_docs:
        curr, depth = queue.popleft()
        if depth >= bounded_hops:
            continue
        neighbors = sorted(
            adj.get(curr, set()),
            key=lambda nid: (
                -docs[nid]["degree"],
                -(parse_legal_date(docs[nid]["effective_from"]) or date.min).toordinal(),
                nid,
            ),
        )
        for nb in neighbors:
            if nb not in selected_ids:
                selected_ids.add(nb)
                queue.append((nb, depth + 1))
                if len(selected_ids) >= max_docs:
                    break

    # Deduplicate edges inside the selected subgraph.
    events: list[dict[str, Any]] = []
    seen_event_keys: set[tuple[str, str, str]] = set()
    category_rank = {"repeal": 0, "amend": 1, "guide": 2, "reference": 3}

    for edge in canonical_edges:
        src = edge["source"]
        tgt = edge["target"]
        if src not in selected_ids or tgt not in selected_ids:
            continue
        key = (src, edge["label"], tgt)
        if key in seen_event_keys:
            continue
        seen_event_keys.add(key)
        events.append(
            {
                "id": edge["id"],
                "source_doc_id": src,
                "source_number": docs[src]["so_ky_hieu"],
                "source_title": docs[src]["title"],
                "source_effective_from": docs[src]["effective_from"] or docs[src]["issue_date"],
                "target_doc_id": tgt,
                "target_number": docs[tgt]["so_ky_hieu"],
                "target_title": docs[tgt]["title"],
                "relation": edge["label"],
                "category": edge["category"],
                "adverse": bool(edge["adverse"]),
            }
        )

    events.sort(
        key=lambda ev: (
            category_rank.get(ev["category"], 9),
            -(parse_legal_date(ev["source_effective_from"]) or date.min).toordinal(),
            ev["source_number"],
        )
    )

    # Pick the strongest direct relationship of each selected document to the seed.
    direct_rel: dict[str, tuple[int, str, str, bool]] = {}
    alerts: list[dict[str, Any]] = []
    seen_alerts: set[tuple[str, str]] = set()

    for edge in canonical_edges:
        src = edge["source"]
        tgt = edge["target"]
        if src != seed_id and tgt != seed_id:
            continue
        other_id = src if tgt == seed_id else tgt
        if other_id not in selected_ids:
            continue
        rank = category_rank.get(edge["category"], 9)
        desc = _relation_description(edge, seed_id)
        prev = direct_rel.get(other_id)
        if prev is None or rank < prev[0]:
            direct_rel[other_id] = (rank, desc, edge["category"], bool(edge["adverse"]))

        is_incoming_change = tgt == seed_id and edge["category"] in ("repeal", "amend")
        is_explicit_change_pointer = src == seed_id and edge["label"].casefold() in (
            "văn bản sửa đổi",
            "văn bản bổ sung",
            "văn bản quy định hết hiệu lực",
        )
        if is_incoming_change or is_explicit_change_pointer:
            alert_cat = "repeal" if edge["category"] == "repeal" else "amend"
            alert_key = (other_id, edge["label"])
            if alert_key not in seen_alerts:
                seen_alerts.add(alert_key)
                actor = docs[other_id]
                alerts.append(
                    {
                        "actor_doc_id": other_id,
                        "actor_number": actor["so_ky_hieu"],
                        "actor_title": actor["title"],
                        "relation": edge["label"],
                        "category": alert_cat,
                        "effective_from": actor["effective_from"] or actor["issue_date"],
                        "state_at_date": compute_state_at_date(
                            actor["effective_from"],
                            actor["effective_to"],
                            actor["legal_status"],
                            as_of,
                        ),
                    }
                )

    alerts.sort(
        key=lambda a: (
            0 if a["category"] == "repeal" else 1,
            -(parse_legal_date(a["effective_from"]) or date.min).toordinal(),
            a["actor_number"],
        )
    )

    doc_items: list[dict[str, Any]] = []
    for nid in selected_ids:
        if nid == seed_id:
            doc_items.append(_public_doc_item(docs[nid], as_of=as_of, is_query=True))
        else:
            rel_info = direct_rel.get(nid)
            doc_items.append(
                _public_doc_item(
                    docs[nid],
                    as_of=as_of,
                    is_query=False,
                    relation_to_query=rel_info[1] if rel_info else "Liên kết gián tiếp (2 cấp)",
                    relation_category=rel_info[2] if rel_info else "reference",
                    adverse=rel_info[3] if rel_info else False,
                )
            )

    doc_items.sort(
        key=lambda d: (
            parse_legal_date(d["effective_from"]) or parse_legal_date(d["issue_date"]) or date.max,
            0 if d["is_query"] else 1,
            d["so_ky_hieu"] or d["doc_id"],
        )
    )

    stats = {
        "total_documents": len(doc_items),
        "total_events": len(events),
        "amend_count": sum(1 for e in events if e["category"] == "amend"),
        "repeal_count": sum(1 for e in events if e["category"] == "repeal"),
        "guide_count": sum(1 for e in events if e["category"] == "guide"),
        "reference_count": sum(1 for e in events if e["category"] == "reference"),
    }

    return {
        "dataset_id": dataset_id,
        "as_of": as_of.isoformat(),
        "degraded": degraded,
        "query_document": _public_doc_item(docs[seed_id], as_of=as_of, is_query=True),
        "alerts": alerts,
        "documents": doc_items,
        "events": events,
        "stats": stats,
    }


class LegalTimelineService:
    @classmethod
    async def _load_active_documents(cls) -> tuple[str, dict[str, dict[str, Any]]]:
        async with session_scope() as session:
            dataset_id = await session.scalar(
                text("SELECT active_dataset_id FROM public.dataset_state WHERE singleton = true")
            )
            if not dataset_id:
                return "", {}
            ds = str(dataset_id)
            chunk_rows = (
                await session.execute(
                    text(
                        "SELECT document_id, count(*)::int AS cnt "
                        "FROM public.chunks WHERE dataset_id = :dataset_id "
                        "GROUP BY document_id"
                    ),
                    {"dataset_id": ds},
                )
            ).mappings().all()
            chunks_map = {str(r["document_id"]): int(r["cnt"]) for r in chunk_rows}

            doc_rows = (
                await session.execute(
                    text(
                        "SELECT id, title, payload "
                        "FROM public.documents WHERE dataset_id = :dataset_id"
                    ),
                    {"dataset_id": ds},
                )
            ).mappings().all()
            docs = {str(r["id"]): _doc_record(r, chunks_map) for r in doc_rows}
            return ds, docs

    @classmethod
    async def _load_edges(cls, dataset_id: str) -> tuple[list[dict[str, Any]], bool]:
        if not dataset_id:
            return [], False
        store: Neo4jGraphStore | None = None
        try:
            store = Neo4jGraphStore()
            async with store.driver.session(database=store.database) as session:
                result = await session.run(
                    """
                    MATCH (s:Document)-[r]->(t:Document)
                    WHERE s.dataset_id = $dataset_id
                      AND t.dataset_id = $dataset_id
                      AND type(r) <> 'ALIAS_OF'
                      AND r.serving_status = 'approved_evidence'
                    RETURN s.id AS source_id,
                           t.id AS target_id,
                           type(r) AS rel_code,
                           coalesce(r.relationship_type, type(r)) AS label,
                           coalesce(r.relationship_id, '') AS relationship_id,
                           coalesce(r.adverse, false) AS adverse
                    """,
                    dataset_id=dataset_id,
                )
                rows = await result.data()
            edges: list[dict[str, Any]] = []
            seen: set[str] = set()
            for idx, row in enumerate(rows):
                src = str(row.get("source_id") or "").strip()
                tgt = str(row.get("target_id") or "").strip()
                if not src or not tgt:
                    continue
                label = normalize_relation_label(row.get("label") or row.get("rel_code"))
                category, adverse = classify_relation(label, bool(row.get("adverse")))
                rid = str(row.get("relationship_id") or f"{src}:{category}:{tgt}:{idx}")
                dedupe = f"{src}|{tgt}|{label}"
                if dedupe in seen:
                    continue
                seen.add(dedupe)
                edges.append(
                    {
                        "id": rid,
                        "source": src,
                        "target": tgt,
                        "label": label,
                        "category": category,
                        "adverse": adverse,
                    }
                )
            return edges, False
        except Exception as error:
            logger.warning("LegalTimeline Neo4j lookup degraded: %s", error)
            return [], True
        finally:
            if store is not None:
                try:
                    await store.close()
                except Exception:
                    pass

    @classmethod
    async def suggest_documents(cls, *, q: str = "", limit: int = 12) -> dict[str, Any]:
        dataset_id, docs = await cls._load_active_documents()
        edges, _ = await cls._load_edges(dataset_id)
        for edge in edges:
            if _is_plausible_edge(edge, docs):
                docs[edge["source"]]["degree"] += 1
                docs[edge["target"]]["degree"] += 1

        bounded_limit = max(1, min(int(limit), 30))
        cleaned_q = (q or "").strip()
        norm_q = normalize_identifier(cleaned_q) if cleaned_q else ""
        lower_q = cleaned_q.casefold()

        scored: list[tuple[tuple[int, int, int, int], dict[str, Any]]] = []
        for doc in docs.values():
            if cleaned_q:
                skh = doc["so_ky_hieu"]
                norm_skh = normalize_identifier(skh) if skh else ""
                lower_skh = skh.casefold()
                lower_title = doc["title"].casefold()
                lower_agency = doc["issuing_body"].casefold()
                lower_prov = doc["province"].casefold()
                if norm_q and norm_skh and norm_q == norm_skh:
                    rank = 0
                elif norm_q and norm_skh and norm_q in norm_skh:
                    rank = 1
                elif lower_q in lower_skh:
                    rank = 2
                elif lower_q in lower_title:
                    rank = 3
                elif lower_q in lower_agency or lower_q in lower_prov:
                    rank = 4
                else:
                    continue
            else:
                if doc["degree"] <= 0:
                    continue
                rank = 0

            is_central = 0 if str(doc["pham_vi"]).casefold() == "trung ương" else 1
            eff = parse_legal_date(doc["effective_from"]) or parse_legal_date(doc["issue_date"])
            scored.append(((rank, -doc["degree"], is_central, -(eff.toordinal() if eff else 0)), doc))

        scored.sort(key=lambda item: item[0])
        items = [
            {
                "doc_id": d["doc_id"],
                "so_ky_hieu": d["so_ky_hieu"],
                "title": d["title"],
                "doc_type": d["doc_type"],
                "issuing_body": d["issuing_body"],
                "pham_vi": d["pham_vi"],
                "province": d["province"],
                "issue_date": d["issue_date"],
                "effective_from": d["effective_from"],
                "effective_to": d["effective_to"],
                "legal_status": d["legal_status"],
                "source_url": d["source_url"],
                "tier": d["tier"],
                "degree": d["degree"],
            }
            for _, d in scored[:bounded_limit]
        ]
        return {
            "dataset_id": dataset_id,
            "query": cleaned_q,
            "total": len(scored),
            "items": items,
        }

    @classmethod
    async def get_timeline(
        cls,
        *,
        doc_query: str,
        as_of: date | None = None,
        hops: int = 1,
    ) -> dict[str, Any]:
        target_date = as_of or date.today()
        dataset_id, docs = await cls._load_active_documents()
        if not dataset_id or not docs:
            raise KeyError("Active dataset is empty")
        edges, degraded = await cls._load_edges(dataset_id)
        for edge in edges:
            if _is_plausible_edge(edge, docs):
                docs[edge["source"]]["degree"] += 1
                docs[edge["target"]]["degree"] += 1

        seed_id = _resolve_seed_doc_id(doc_query, docs)
        if not seed_id:
            raise KeyError(f"Document not found: {doc_query}")

        return _build_timeline_payload(
            dataset_id=dataset_id,
            seed_id=seed_id,
            docs=docs,
            all_edges=edges,
            as_of=target_date,
            hops=hops,
            degraded=degraded,
        )

    @classmethod
    async def get_document_preview(cls, doc_id: str) -> dict[str, Any]:
        cleaned_id = str(doc_id or "").strip()
        if not cleaned_id:
            raise KeyError("Document not found")
        dataset_id, docs = await cls._load_active_documents()
        if not dataset_id or cleaned_id not in docs:
            raise KeyError("Document not found")

        async with session_scope() as session:
            chunk_rows = (
                await session.execute(
                    text(
                        "SELECT chunk_id, chunk_order, coalesce(section_title, '') AS section_title, text "
                        "FROM public.chunks "
                        "WHERE dataset_id = :dataset_id AND document_id = :doc_id "
                        "ORDER BY chunk_order ASC LIMIT 12"
                    ),
                    {"dataset_id": dataset_id, "doc_id": cleaned_id},
                )
            ).mappings().all()

        base = docs[cleaned_id]
        return {
            "dataset_id": dataset_id,
            "doc_id": cleaned_id,
            "so_ky_hieu": base["so_ky_hieu"],
            "title": base["title"],
            "doc_type": base["doc_type"],
            "issuing_body": base["issuing_body"],
            "pham_vi": base["pham_vi"],
            "province": base["province"],
            "issue_date": base["issue_date"],
            "effective_from": base["effective_from"],
            "effective_to": base["effective_to"],
            "legal_status": base["legal_status"],
            "source_url": base["source_url"],
            "tier": base["tier"],
            "chunks_count": base["chunks_count"],
            "chunks": [
                {
                    "chunk_id": str(c["chunk_id"]),
                    "chunk_order": int(c["chunk_order"] or 0),
                    "section_title": str(c["section_title"] or ""),
                    "text": str(c["text"] or "")[:900],
                }
                for c in chunk_rows
            ],
        }


__all__ = [
    "LegalTimelineService",
    "classify_relation",
    "compute_state_at_date",
    "normalize_relation_label",
    "parse_legal_date",
]
