"""Read-only Neo4j knowledge graph and Neon legal document explorer service."""
from __future__ import annotations

import logging
import re
from collections import Counter, deque
from typing import Any

from sqlalchemy import text

from src.db.session import session_scope
from src.integrations.neo4j import Neo4jGraphStore
from src.services.retrieval import normalize_identifier

logger = logging.getLogger(__name__)


def classify_tier(doc_type: str, pham_vi: str, issuing_body: str, so_ky_hieu: str) -> str:
    """Classify a Vietnamese legal instrument into a display tier."""
    dt = (doc_type or "").casefold()
    pv = (pham_vi or "").casefold()
    agency = (issuing_body or "").casefold()
    skh = (so_ky_hieu or "").upper()

    if "luật" in dt or "qh1" in skh.lower() or "/qh" in skh.lower():
        if "nghị quyết" not in dt:
            return "law"
    if "nghị định" in dt or "nđ-cp" in skh.lower() or "nd-cp" in skh.lower():
        return "decree"
    if "thông tư" in dt or "tt-" in skh.lower() or "ttlt-" in skh.lower():
        return "circular"
    if (
        pv == "địa phương"
        or "hà nội" in pv
        or "hđnd" in agency
        or "ubnd" in agency
        or "sở y tế" in agency
        or "nq-hđnd" in skh.lower()
        or "qđ-ubnd" in skh.lower()
    ):
        return "local"
    return "decision"


def _matches_scope(meta: dict[str, Any], scope: str) -> bool:
    s = (scope or "all").strip().casefold()
    if s in {"", "all"}:
        return True
    pv = str(meta.get("pham_vi") or "").casefold()
    province = str(meta.get("province") or "").casefold()
    title = str(meta.get("title") or "").casefold()
    agency = str(meta.get("issuing_body") or "").casefold()
    is_central = pv == "trung ương"
    is_hanoi = (
        "hà nội" in province
        or "hà nội" in pv
        or "hà nội" in title
        or "hà nội" in agency
        or "thủ đô" in title
    )
    if s == "central":
        return is_central
    if s == "hanoi":
        return is_hanoi
    if s == "local":
        return not is_central
    return True


def _doc_meta(row: Any, chunks_map: dict[str, int]) -> dict[str, Any]:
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
    legal_status = str(meta.get("tinh_trang_hieu_luc") or meta.get("legal_status") or "").strip()
    source_url = str(meta.get("source_url") or "").strip()
    if not source_url and doc_id.isdigit():
        source_url = f"https://vbpl.vn/van-ban/chi-tiet/--{doc_id}"
    title = str(row["title"] or "").strip()
    return {
        "doc_id": doc_id,
        "title": title,
        "so_ky_hieu": so_ky_hieu,
        "doc_type": doc_type,
        "issuing_body": issuing_body,
        "pham_vi": pham_vi,
        "province": province,
        "issue_date": issue_date,
        "effective_from": effective_from,
        "legal_status": legal_status,
        "source_url": source_url,
        "tier": classify_tier(doc_type, pham_vi, issuing_body, so_ky_hieu),
        "chunks_count": int(chunks_map.get(doc_id, 0)),
        "degree": 0,
        "in_degree": 0,
        "out_degree": 0,
    }


def _date_sort_key(value: str) -> str:
    raw = (value or "").strip()
    if re.match(r"^\d{4}-\d{2}-\d{2}", raw):
        return raw[:10]
    m = re.match(r"^(\d{2})/(\d{2})/(\d{4})", raw)
    if m:
        return f"{m.group(3)}-{m.group(2)}-{m.group(1)}"
    return ""


def _make_snippet(content: str, needle: str, width: int = 180) -> str:
    if not content or not needle:
        return ""
    lower = content.casefold()
    idx = lower.find(needle.casefold())
    if idx < 0:
        return ""
    start = max(0, idx - width // 3)
    end = min(len(content), idx + len(needle) + (width * 2) // 3)
    snippet = " ".join(content[start:end].split())
    if start > 0:
        snippet = "…" + snippet
    if end < len(content):
        snippet = snippet + "…"
    return snippet


class KnowledgeGraphService:
    @classmethod
    async def _load_active_corpus(cls) -> tuple[str, dict[str, dict[str, Any]], int]:
        async with session_scope() as session:
            dataset_id = await session.scalar(
                text("SELECT active_dataset_id FROM public.dataset_state WHERE singleton = true")
            )
            if not dataset_id:
                return "", {}, 0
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
            total_chunks = sum(chunks_map.values())

            doc_rows = (
                await session.execute(
                    text(
                        "SELECT id, title, payload "
                        "FROM public.documents WHERE dataset_id = :dataset_id"
                    ),
                    {"dataset_id": ds},
                )
            ).mappings().all()
            docs = {str(r["id"]): _doc_meta(r, chunks_map) for r in doc_rows}
            return ds, docs, total_chunks

    @classmethod
    async def _load_neo4j_edges(cls, dataset_id: str) -> tuple[int, list[dict[str, Any]]]:
        if not dataset_id:
            return 0, []
        store: Neo4jGraphStore | None = None
        try:
            store = Neo4jGraphStore()
            async with store.driver.session(database=store.database) as session:
                node_count = int(
                    (
                        await (
                            await session.run(
                                "MATCH (n:Document) WHERE n.dataset_id = $dataset_id RETURN count(n) AS c",
                                dataset_id=dataset_id,
                            )
                        ).single()
                    )["c"]
                )
                rel_result = await session.run(
                    """
                    MATCH (s:Document)-[r]->(t:Document)
                    WHERE s.dataset_id = $dataset_id
                      AND t.dataset_id = $dataset_id
                      AND type(r) <> 'ALIAS_OF'
                      AND r.serving_status = 'approved_evidence'
                    RETURN s.id AS source_id,
                           coalesce(s.name, s.id) AS source_name,
                           t.id AS target_id,
                           coalesce(t.name, t.id) AS target_name,
                           type(r) AS rel_code,
                           coalesce(r.relationship_type, type(r)) AS label,
                           coalesce(r.relationship_id, '') AS relationship_id,
                           coalesce(r.adverse, false) AS adverse
                    """,
                    dataset_id=dataset_id,
                )
                rows = await rel_result.data()
            edges: list[dict[str, Any]] = []
            seen: set[str] = set()
            for idx, row in enumerate(rows):
                src = str(row.get("source_id") or "").strip()
                tgt = str(row.get("target_id") or "").strip()
                if not src or not tgt:
                    continue
                rel_code = str(row.get("rel_code") or "RELATED").strip()
                label = str(row.get("label") or rel_code).strip()
                rid = str(row.get("relationship_id") or f"{src}:{rel_code}:{tgt}:{idx}")
                dedupe = f"{src}|{tgt}|{label}"
                if dedupe in seen:
                    continue
                seen.add(dedupe)
                edges.append(
                    {
                        "id": rid,
                        "source": src,
                        "target": tgt,
                        "rel_code": rel_code,
                        "label": label,
                        "adverse": bool(row.get("adverse")),
                        "source_name": str(row.get("source_name") or src),
                        "target_name": str(row.get("target_name") or tgt),
                    }
                )
            return node_count, edges
        except Exception as error:
            logger.warning("Failed to load Neo4j edges for explorer: %s", error)
            return 0, []
        finally:
            if store is not None:
                try:
                    await store.close()
                except Exception:
                    pass

    @classmethod
    async def get_graph_overview(
        cls,
        *,
        focus_id: str = "",
        hops: int = 1,
        scope: str = "all",
        relation: str = "all",
        limit_nodes: int = 120,
    ) -> dict[str, Any]:
        dataset_id, docs, total_chunks = await cls._load_active_corpus()
        total_nodes, all_edges = await cls._load_neo4j_edges(dataset_id)
        bounded_limit = max(10, min(int(limit_nodes), 220))
        bounded_hops = max(1, min(int(hops), 2))

        rel_counter: Counter[str] = Counter()
        for edge in all_edges:
            rel_counter[edge["label"]] += 1
            for key in ("source", "target"):
                nid = edge[key]
                if nid not in docs:
                    fallback_name = edge["source_name"] if key == "source" else edge["target_name"]
                    docs[nid] = {
                        "doc_id": nid,
                        "title": fallback_name,
                        "so_ky_hieu": "",
                        "doc_type": "",
                        "issuing_body": "",
                        "pham_vi": "",
                        "province": "",
                        "issue_date": "",
                        "effective_from": "",
                        "legal_status": "",
                        "source_url": "",
                        "tier": "decision",
                        "chunks_count": 0,
                        "degree": 0,
                        "in_degree": 0,
                        "out_degree": 0,
                    }
            docs[edge["source"]]["out_degree"] += 1
            docs[edge["target"]]["in_degree"] += 1
            docs[edge["source"]]["degree"] += 1
            docs[edge["target"]]["degree"] += 1

        connected_nodes = sum(1 for d in docs.values() if d["degree"] > 0)

        rel_filter = (relation or "all").strip()
        if rel_filter and rel_filter.casefold() != "all":
            needle = rel_filter.casefold()
            filtered_edges = [
                e for e in all_edges
                if e["label"].casefold() == needle or e["rel_code"].casefold() == needle
            ]
        else:
            filtered_edges = all_edges

        focus_clean = (focus_id or "").strip()
        selected_ids: set[str] = set()
        if focus_clean and focus_clean in docs:
            adj: dict[str, set[str]] = {}
            for edge in filtered_edges:
                adj.setdefault(edge["source"], set()).add(edge["target"])
                adj.setdefault(edge["target"], set()).add(edge["source"])
            queue: deque[tuple[str, int]] = deque([(focus_clean, 0)])
            selected_ids.add(focus_clean)
            while queue and len(selected_ids) < bounded_limit:
                curr, depth = queue.popleft()
                if depth >= bounded_hops:
                    continue
                neighbors = sorted(
                    adj.get(curr, set()),
                    key=lambda nid: (-docs[nid]["degree"], nid),
                )
                for nb in neighbors:
                    if nb not in selected_ids:
                        selected_ids.add(nb)
                        queue.append((nb, depth + 1))
                        if len(selected_ids) >= bounded_limit:
                            break
        else:
            scoped = [d for d in docs.values() if _matches_scope(d, scope)]
            if rel_filter and rel_filter.casefold() != "all":
                active_rel_ids = {e["source"] for e in filtered_edges} | {e["target"] for e in filtered_edges}
                scoped = [d for d in scoped if d["doc_id"] in active_rel_ids]
            scoped.sort(
                key=lambda d: (
                    -d["degree"],
                    0 if str(d.get("pham_vi") or "").casefold() == "trung ương" else 1,
                    "" if not d.get("issue_date") else f"~{_date_sort_key(d['issue_date'])}",
                    d["doc_id"],
                ),
            )
            # Prefer connected nodes when showing the global graph unless scope has none.
            connected_scoped = [d for d in scoped if d["degree"] > 0]
            chosen = connected_scoped[:bounded_limit] if connected_scoped else scoped[:bounded_limit]
            selected_ids = {d["doc_id"] for d in chosen}

        display_edges = [
            {
                "id": e["id"],
                "source": e["source"],
                "target": e["target"],
                "rel_code": e["rel_code"],
                "label": e["label"],
                "adverse": e["adverse"],
            }
            for e in filtered_edges
            if e["source"] in selected_ids and e["target"] in selected_ids
        ]
        display_nodes = sorted(
            (docs[nid] for nid in selected_ids if nid in docs),
            key=lambda d: (0 if d["doc_id"] == focus_clean else 1, -d["degree"], d["doc_id"]),
        )

        return {
            "dataset_id": dataset_id,
            "focus_id": focus_clean if focus_clean in docs else "",
            "hops": bounded_hops,
            "stats": {
                "total_documents": len(docs),
                "total_chunks": total_chunks,
                "total_nodes": total_nodes or len(docs),
                "total_edges": len(all_edges),
                "connected_nodes": connected_nodes,
                "displayed_nodes": len(display_nodes),
                "displayed_edges": len(display_edges),
                "relation_types": [
                    {"label": label, "count": count}
                    for label, count in rel_counter.most_common(12)
                ],
            },
            "nodes": display_nodes,
            "edges": display_edges,
        }

    @classmethod
    async def search_documents(
        cls,
        *,
        q: str = "",
        scope: str = "all",
        connected_only: bool = False,
        limit: int = 80,
    ) -> dict[str, Any]:
        dataset_id, docs, _ = await cls._load_active_corpus()
        _, all_edges = await cls._load_neo4j_edges(dataset_id)
        for edge in all_edges:
            if edge["source"] in docs:
                docs[edge["source"]]["degree"] += 1
            if edge["target"] in docs:
                docs[edge["target"]]["degree"] += 1

        bounded_limit = max(1, min(int(limit), 200))
        cleaned_q = (q or "").strip()
        norm_q = normalize_identifier(cleaned_q) if cleaned_q else ""

        content_hits: dict[str, str] = {}
        if cleaned_q and dataset_id:
            async with session_scope() as session:
                like_q = f"%{cleaned_q}%"
                rows = (
                    await session.execute(
                        text(
                            """
                            SELECT id, content_text
                            FROM public.documents
                            WHERE dataset_id = :dataset_id
                              AND (
                                  document_search_vector @@ plainto_tsquery('simple', :q)
                                  OR title ILIKE :like_q
                                  OR content_text ILIKE :like_q
                                  OR signature_normalized ILIKE :norm_like
                                  OR coalesce(payload->'metadata'->>'so_ky_hieu', '') ILIKE :like_q
                                  OR coalesce(payload->'metadata'->>'co_quan_ban_hanh', '') ILIKE :like_q
                              )
                            LIMIT 120
                            """
                        ),
                        {
                            "dataset_id": dataset_id,
                            "q": cleaned_q,
                            "like_q": like_q,
                            "norm_like": f"%{norm_q}%" if norm_q else like_q,
                        },
                    )
                ).mappings().all()
                for row in rows:
                    doc_id = str(row["id"])
                    content_hits[doc_id] = _make_snippet(str(row["content_text"] or ""), cleaned_q)

        results: list[tuple[tuple[int, int, str], dict[str, Any]]] = []
        lower_q = cleaned_q.casefold()
        for doc in docs.values():
            if not _matches_scope(doc, scope):
                continue
            if connected_only and doc["degree"] <= 0:
                continue

            if cleaned_q:
                skh = doc["so_ky_hieu"].casefold()
                title = doc["title"].casefold()
                agency = doc["issuing_body"].casefold()
                province = doc["province"].casefold()
                in_content = doc["doc_id"] in content_hits
                if norm_q and norm_q in normalize_identifier(doc["so_ky_hieu"]):
                    score = 0
                elif lower_q in skh:
                    score = 1
                elif lower_q in title:
                    score = 2
                elif lower_q in agency or lower_q in province:
                    score = 3
                elif in_content:
                    score = 4
                else:
                    continue
            else:
                score = 0 if doc["degree"] > 0 else 1

            item = {
                "doc_id": doc["doc_id"],
                "title": doc["title"],
                "so_ky_hieu": doc["so_ky_hieu"],
                "doc_type": doc["doc_type"],
                "issuing_body": doc["issuing_body"],
                "pham_vi": doc["pham_vi"],
                "province": doc["province"],
                "issue_date": doc["issue_date"],
                "effective_from": doc["effective_from"],
                "legal_status": doc["legal_status"],
                "source_url": doc["source_url"],
                "tier": doc["tier"],
                "chunks_count": doc["chunks_count"],
                "degree": doc["degree"],
                "snippet": content_hits.get(doc["doc_id"], ""),
            }
            sort_date = _date_sort_key(doc["issue_date"])
            results.append(((score, -doc["degree"], sort_date), item))

        results.sort(key=lambda pair: (pair[0][0], pair[0][1], "" if not pair[0][2] else f"~{pair[0][2]}"))
        items = [pair[1] for pair in results[:bounded_limit]]
        return {
            "dataset_id": dataset_id,
            "query": cleaned_q,
            "total": len(results),
            "items": items,
        }

    @classmethod
    async def get_document_detail(cls, doc_id: str) -> dict[str, Any]:
        cleaned_id = str(doc_id or "").strip()
        if not cleaned_id:
            raise KeyError("Document not found")

        dataset_id, docs, _ = await cls._load_active_corpus()
        if not dataset_id or cleaned_id not in docs:
            raise KeyError("Document not found")

        _, all_edges = await cls._load_neo4j_edges(dataset_id)
        neighbors: list[dict[str, Any]] = []
        for edge in all_edges:
            if edge["source"] == cleaned_id:
                other_id = edge["target"]
                direction = "outbound"
            elif edge["target"] == cleaned_id:
                other_id = edge["source"]
                direction = "inbound"
            else:
                continue
            other = docs.get(other_id)
            neighbors.append(
                {
                    "doc_id": other_id,
                    "so_ky_hieu": str(other["so_ky_hieu"]) if other else "",
                    "title": str(other["title"]) if other else other_id,
                    "tier": other["tier"] if other else "decision",
                    "pham_vi": str(other["pham_vi"]) if other else "",
                    "direction": direction,
                    "label": edge["label"],
                    "adverse": bool(edge["adverse"]),
                }
            )
        neighbors.sort(key=lambda n: (0 if n["direction"] == "outbound" else 1, n["label"], n["so_ky_hieu"]))

        async with session_scope() as session:
            row = (
                await session.execute(
                    text(
                        "SELECT content_text FROM public.documents "
                        "WHERE dataset_id = :dataset_id AND id = :doc_id"
                    ),
                    {"dataset_id": dataset_id, "doc_id": cleaned_id},
                )
            ).mappings().first()
            full_text = str(row["content_text"] or "") if row else ""
            chunk_rows = (
                await session.execute(
                    text(
                        "SELECT chunk_id, chunk_order, coalesce(section_title, '') AS section_title, text "
                        "FROM public.chunks "
                        "WHERE dataset_id = :dataset_id AND document_id = :doc_id "
                        "ORDER BY chunk_order ASC LIMIT 30"
                    ),
                    {"dataset_id": dataset_id, "doc_id": cleaned_id},
                )
            ).mappings().all()

        base = docs[cleaned_id]
        return {
            "dataset_id": dataset_id,
            "doc_id": cleaned_id,
            "title": base["title"],
            "so_ky_hieu": base["so_ky_hieu"],
            "doc_type": base["doc_type"],
            "issuing_body": base["issuing_body"],
            "pham_vi": base["pham_vi"],
            "province": base["province"],
            "issue_date": base["issue_date"],
            "effective_from": base["effective_from"],
            "legal_status": base["legal_status"],
            "source_url": base["source_url"],
            "tier": base["tier"],
            "content_text": full_text[:80_000],
            "content_length": len(full_text),
            "chunks_count": base["chunks_count"],
            "degree": len(neighbors),
            "neighbors": neighbors,
            "chunks": [
                {
                    "chunk_id": str(c["chunk_id"]),
                    "chunk_order": int(c["chunk_order"] or 0),
                    "section_title": str(c["section_title"] or ""),
                    "text": str(c["text"] or ""),
                }
                for c in chunk_rows
            ],
        }


__all__ = ["KnowledgeGraphService", "classify_tier"]
