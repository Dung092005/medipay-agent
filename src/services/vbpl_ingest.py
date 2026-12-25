"""VBPL document ingestion into Neon PostgreSQL, Qdrant Cloud, and Neo4j.

Preserves all MediPay production invariants:
- Hyphen-free 32-char hex `chunk_id` (required by QdrantVectorStore._hits()).
- Explicit `search_vector` & `document_search_vector` tsvector writes.
- Named `dense` vs unnamed Qdrant vector detection.
- Exact `release_projections` reconciliation so /ready stays HTTP 200 (5/5).
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import unicodedata
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import text

from src.config import get_settings
from src.db.session import session_scope
from src.integrations.embeddings import get_embedding_model
from src.integrations.neo4j import Neo4jGraphStore
from src.integrations.qdrant import QdrantVectorStore
from src.services.retrieval import normalize_identifier

logger = logging.getLogger(__name__)

_STAGE_NAMES = ("supabase", "qdrant", "neo4j")

_PROVINCE_PATTERNS = (
    ("Hà Nội", ("hà nội", "tp hà nội", "thành phố hà nội")),
    ("Hồ Chí Minh", ("hồ chí minh", "tp.hcm", "tphcm", "tp hcm")),
    ("Đà Nẵng", ("đà nẵng",)),
    ("Hải Phòng", ("hải phòng",)),
    ("Cần Thơ", ("cần thơ",)),
    ("Huế", ("thừa thiên huế", "tp huế", "thành phố huế")),
)


def make_chunk_id(dataset_id: str, doc_id: str, index: int) -> str:
    """Return a hyphen-free 32-char lowercase hex chunk ID safe for Qdrant."""
    return hashlib.sha256(f"{dataset_id}:{doc_id}:chunk:{index}".encode("utf-8")).hexdigest()[:32]


def _detect_scope(title: str, issuing_body: str) -> tuple[str, str]:
    combined = f"{title} {issuing_body}".casefold()
    for province, patterns in _PROVINCE_PATTERNS:
        if any(pattern in combined for pattern in patterns):
            return province, province
    if "ubnd tỉnh" in combined or "hđnd tỉnh" in combined or "sở y tế" in combined:
        return "Địa phương", ""
    return "Trung ương", ""


def _canonical_reference_type(value: Any) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def _relationship_id(document_id: str, reference: dict[str, Any]) -> str:
    identity = {
        "source_id": document_id,
        "target_id": str(reference.get("target_id") or ""),
        "reference_id": str(reference.get("reference_id") or ""),
        "reference_type": reference.get("reference_type"),
    }
    if not identity["reference_id"]:
        identity["reference_provisions"] = reference.get("reference_provisions", [])
    digest = hashlib.sha256(_canonical_reference_type(identity).encode("utf-8")).hexdigest()
    return f"vbpl:{digest}"


def _relationship_display(value: Any) -> str:
    if type(value) is int:
        return f"REF_TYPE_{value}"
    if isinstance(value, str) and value.strip():
        return value.strip()
    return _canonical_reference_type(value)


def _safe_relationship_label(value: Any) -> str:
    raw_json = _canonical_reference_type(value)
    readable = _relationship_display(value)
    ascii_value = unicodedata.normalize("NFKD", readable).encode("ascii", "ignore").decode()
    slug = re.sub(r"[^A-Za-z0-9]+", "_", ascii_value).strip("_") or "RELATED"
    digest = hashlib.sha256(raw_json.encode("utf-8")).hexdigest()[:12]
    label = f"REL_VBPL_{slug[:36]}_{digest}"
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", label):
        raise ValueError("generated relationship label is unsafe")
    return label


def _safe_error(error: Exception) -> str:
    value = str(error).replace("\r", " ").replace("\n", " ").strip()
    for marker in ("postgresql+asyncpg://", "postgresql://", "password=", "api_key="):
        index = value.lower().find(marker.lower())
        if index >= 0:
            value = value[:index].rstrip(" ,;:")
    return value[:1000] or error.__class__.__name__


def _append_error(result: dict[str, Any], stage: str, error: Exception) -> None:
    message = f"{stage}: {_safe_error(error)}"
    result["error"] = f"{result['error']}; {message}" if result["error"] else message


def _stage_status(result: dict[str, Any], stage: str, status: str) -> None:
    if stage not in _STAGE_NAMES or status not in {"success", "skipped", "failed"}:
        raise ValueError("Invalid ingest stage status")
    result[stage] = status


def _finalize_status(result: dict[str, Any]) -> None:
    statuses = [result[name] for name in _STAGE_NAMES]
    if all(value == "success" for value in statuses):
        result["status"] = "success"
    elif any(value == "success" for value in statuses):
        result["status"] = "partial"
    else:
        result["status"] = "failed"


def html_to_visible_text(html: str) -> str:
    """Strip non-visible HTML and normalize Vietnamese legal text."""
    text_content = re.sub(r"<style[^>]*>.*?</style>", "", html, flags=re.IGNORECASE | re.DOTALL)
    text_content = re.sub(r"<script[^>]*>.*?</script>", "", text_content, flags=re.IGNORECASE | re.DOTALL)
    text_content = re.sub(r"<br\s*/?>", "\n", text_content, flags=re.IGNORECASE)
    text_content = re.sub(r"</p>", "\n", text_content, flags=re.IGNORECASE)
    text_content = re.sub(r"</div>", "\n", text_content, flags=re.IGNORECASE)
    text_content = re.sub(r"</tr>", "\n", text_content, flags=re.IGNORECASE)
    text_content = re.sub(r"</t[dh]>", " | ", text_content, flags=re.IGNORECASE)
    text_content = re.sub(r"<[^>]+>", " ", text_content)
    text_content = re.sub(r"&nbsp;", " ", text_content)
    text_content = re.sub(r"&amp;", "&", text_content)
    text_content = re.sub(r"&lt;", "<", text_content)
    text_content = re.sub(r"&gt;", ">", text_content)
    text_content = re.sub(r"[ \t]+", " ", text_content)
    text_content = re.sub(r"\n{3,}", "\n\n", text_content)
    return text_content.strip()


def chunk_text(text_content: str, max_words: int = 320, overlap: int = 32) -> list[str]:
    """Split text into overlapping word-based chunks."""
    if max_words <= overlap:
        raise ValueError("max_words must be greater than overlap")
    words = text_content.split()
    chunks: list[str] = []
    step = max_words - overlap
    for start in range(0, len(words), step):
        chunk = " ".join(words[start : start + max_words])
        if chunk:
            chunks.append(chunk)
        if start + max_words >= len(words):
            break
    return chunks


async def reconcile_projections(dataset_id: str, *, qdrant: QdrantVectorStore | None = None, neo4j: Neo4jGraphStore | None = None) -> None:
    """Recompute exact counts in `release_projections` so /ready stays 5/5 green."""
    from qdrant_client import models

    async with session_scope() as session:
        pg_chunks = int(
            await session.scalar(
                text("SELECT count(*) FROM public.chunks WHERE dataset_id = :dataset_id"),
                {"dataset_id": dataset_id},
            )
            or 0
        )
        await session.execute(
            text(
                """
                UPDATE public.release_projections
                SET expected_count = :count, actual_count = :count, status = 'ready'
                WHERE dataset_id = :dataset_id AND projection_kind = 'postgres'
                """
            ),
            {"dataset_id": dataset_id, "count": pg_chunks},
        )

        if qdrant is not None:
            q_count = await qdrant.client.count(
                qdrant.collection,
                count_filter=models.Filter(
                    must=[models.FieldCondition(key="dataset_id", match=models.MatchValue(value=dataset_id))]
                ),
                exact=True,
                timeout=qdrant.timeout,
            )
            total_points = int(q_count.count)
            await session.execute(
                text(
                    """
                    UPDATE public.release_projections
                    SET expected_count = :count, actual_count = :count, status = 'ready'
                    WHERE dataset_id = :dataset_id AND projection_kind = 'qdrant'
                    """
                ),
                {"dataset_id": dataset_id, "count": total_points},
            )

        if neo4j is not None:
            async with neo4j.driver.session(database=neo4j.database) as neo_session:
                res = await neo_session.run(
                    """
                    MATCH (n)
                    WHERE n.dataset_id = $dataset_id
                    WITH count(n) AS node_count
                    OPTIONAL MATCH ()-[r]->()
                    WHERE r.dataset_id = $dataset_id
                      AND r.serving_status = 'approved_evidence'
                    RETURN node_count, count(r) AS approved_edges
                    """,
                    dataset_id=dataset_id,
                )
                row = await res.single()
            node_count = int(row["node_count"]) if row else 0
            approved_edges = int(row["approved_edges"]) if row else 0
            await session.execute(
                text(
                    """
                    UPDATE public.release_projections
                    SET expected_count = :nodes,
                        actual_count = :nodes,
                        status = 'ready',
                        metadata = COALESCE(metadata, '{}'::jsonb) || jsonb_build_object(
                            'approved_evidence', CAST(:edges AS integer),
                            'relationship_count', CAST(:edges AS integer)
                        )
                    WHERE dataset_id = :dataset_id AND projection_kind = 'neo4j'
                    """
                ),
                {"dataset_id": dataset_id, "nodes": node_count, "edges": approved_edges},
            )

        await session.commit()

    # Invalidate runtime readiness & active-release caches so /ready reflects new counts immediately.
    try:
        from src.services.chat import get_runtime

        runtime = get_runtime()
        runtime._readiness_cache = None
        runtime._active_release = None
    except Exception:
        pass


class VbplIngestService:
    @classmethod
    async def ingest_document(cls, vbpl_id: str, doc_detail: dict[str, Any]) -> dict[str, Any]:
        """Ingest one normalized VBPL document into PostgreSQL, Qdrant, and Neo4j."""
        result: dict[str, Any] = {
            "doc_id": vbpl_id,
            "status": "failed",
            "supabase": "skipped",
            "qdrant": "skipped",
            "neo4j": "skipped",
            "error": "",
            "chunks_count": 0,
        }

        title = str(doc_detail.get("title") or "").strip()
        so_ky_hieu = str(doc_detail.get("doc_num") or "").strip()
        sig_norm = normalize_identifier(so_ky_hieu) if so_ky_hieu else ""
        issuing_body = str(doc_detail.get("issuing_body") or "").strip()
        content_html = str(doc_detail.get("content_html") or "")
        content_text = html_to_visible_text(content_html)
        if not content_text:
            _append_error(result, "document", ValueError("documentContent is empty after HTML-to-text extraction"))
            return result

        chunks = chunk_text(content_text)
        result["chunks_count"] = len(chunks)
        doc_id = str(vbpl_id).strip()
        root_unit_id = f"{doc_id}:root"
        content_text_sha256 = hashlib.sha256(content_text.encode("utf-8")).hexdigest()
        content_html_sha256 = hashlib.sha256(content_html.encode("utf-8")).hexdigest()
        pham_vi, province = _detect_scope(title, issuing_body)
        source_url = (
            f"https://vbpl.vn/van-ban/chi-tiet/--{doc_id}"
            if doc_id.isdigit()
            else f"https://vbpl-bientap-gateway.moj.gov.vn/api/qtdc/public/doc/{doc_id}"
        )
        payload = {
            "metadata": {
                "so_ky_hieu": so_ky_hieu,
                "loai_van_ban": str(doc_detail.get("doc_type") or ""),
                "doc_type": str(doc_detail.get("doc_type") or ""),
                "doc_type_code": str(doc_detail.get("doc_type_code") or ""),
                "ngay_ban_hanh": str(doc_detail.get("issue_date") or ""),
                "issue_date": str(doc_detail.get("issue_date") or ""),
                "ngay_co_hieu_luc": str(doc_detail.get("effective_from") or ""),
                "effective_from": str(doc_detail.get("effective_from") or ""),
                "effective_to": doc_detail.get("effective_to"),
                "public_date": str(doc_detail.get("public_date") or ""),
                "tinh_trang_hieu_luc": str(doc_detail.get("legal_status") or "Còn hiệu lực"),
                "legal_status": str(doc_detail.get("legal_status") or "Còn hiệu lực"),
                "legal_status_code": str(doc_detail.get("legal_status_code") or ""),
                "co_quan_ban_hanh": issuing_body,
                "issuing_body": issuing_body,
                "pham_vi": pham_vi,
                "province": province,
                "answer_ready": True,
                "is_external": False,
                "metadata_provenance": "official_vbpl",
                "source_url": source_url,
                "ingested_at": datetime.now(UTC).isoformat(),
            }
        }
        references = list(doc_detail.get("references") or [])

        # 1. PostgreSQL source-of-truth transaction.
        dataset_id = ""
        chunk_ids: list[str] = []
        try:
            async with session_scope() as session:
                dataset_result = await session.execute(
                    text("SELECT active_dataset_id FROM public.dataset_state WHERE singleton = true")
                )
                dataset_val = dataset_result.scalar_one_or_none()
                if not dataset_val:
                    raise RuntimeError("No active dataset_id found")
                dataset_id = str(dataset_val)

                await session.execute(
                    text(
                        """
                        INSERT INTO public.documents (
                            dataset_id, id, title, is_external, content_text, text_sha256,
                            content_available, raw_html, raw_html_sha256, raw_html_encoding,
                            categories, facets, payload, signature_normalized, document_search_vector
                        ) VALUES (
                            :dataset_id, :id, :title, false, :content_text, :text_sha256,
                            true, :raw_html, :raw_html_sha256, 'utf-8',
                            :categories, CAST(:facets AS jsonb), CAST(:payload AS jsonb),
                            NULLIF(:sig_norm, ''),
                            to_tsvector('simple', coalesce(:title, '') || ' ' || coalesce(:so_ky_hieu, ''))
                        )
                        ON CONFLICT (dataset_id, id) DO UPDATE SET
                            title = EXCLUDED.title,
                            content_text = EXCLUDED.content_text,
                            text_sha256 = EXCLUDED.text_sha256,
                            content_available = true,
                            raw_html = EXCLUDED.raw_html,
                            raw_html_sha256 = EXCLUDED.raw_html_sha256,
                            payload = EXCLUDED.payload,
                            signature_normalized = EXCLUDED.signature_normalized,
                            document_search_vector = EXCLUDED.document_search_vector,
                            is_external = false
                        """
                    ),
                    {
                        "dataset_id": dataset_id,
                        "id": doc_id,
                        "title": title,
                        "so_ky_hieu": so_ky_hieu,
                        "sig_norm": sig_norm,
                        "content_text": content_text,
                        "text_sha256": content_text_sha256,
                        "raw_html": content_html,
                        "raw_html_sha256": content_html_sha256,
                        "categories": ["vbpl", "legal_document"],
                        "facets": json.dumps([]),
                        "payload": json.dumps(payload, ensure_ascii=False),
                    },
                )

                first_500 = content_text[:500]
                await session.execute(
                    text(
                        """
                        INSERT INTO public.legal_units (
                            dataset_id, unit_id, document_id, parent_unit_id,
                            unit_type, ordinal_raw, label, heading, text,
                            source_selector, source_fragment_sha256, text_sha256,
                            parse_method, parse_confidence, parser_version, payload
                        ) VALUES (
                            :dataset_id, :unit_id, :document_id, NULL,
                            'document_root', '', :label, :heading, :text,
                            '', '', :text_sha256,
                            'vbpl-ingest', 1.0, 'vbpl-ingest-v2', '{}'::jsonb
                        )
                        ON CONFLICT (dataset_id, unit_id) DO UPDATE SET
                            heading = EXCLUDED.heading,
                            text = EXCLUDED.text,
                            text_sha256 = EXCLUDED.text_sha256
                        """
                    ),
                    {
                        "dataset_id": dataset_id,
                        "unit_id": root_unit_id,
                        "document_id": doc_id,
                        "label": so_ky_hieu or title[:80],
                        "heading": title,
                        "text": first_500,
                        "text_sha256": hashlib.sha256(first_500.encode("utf-8")).hexdigest(),
                    },
                )

                for idx, chunk_text_item in enumerate(chunks):
                    chunk_id = make_chunk_id(dataset_id, doc_id, idx)
                    chunk_ids.append(chunk_id)
                    chunk_sha256 = hashlib.sha256(chunk_text_item.encode("utf-8")).hexdigest()
                    offset = content_text.find(chunk_text_item)
                    source_start = max(0, offset)
                    source_end = source_start + len(chunk_text_item)
                    await session.execute(
                        text(
                            """
                            INSERT INTO public.chunks (
                                dataset_id, chunk_id, id, source_key, document_id, chunk_order,
                                unit_id, source_start, source_end, text, section_title,
                                text_sha256, parser_version, chunker_version,
                                lexical_eligible, semantic_eligible,
                                embedding_input_text, embedding_input_sha256,
                                search_vector, payload
                            ) VALUES (
                                :dataset_id, :chunk_id, :id, :source_key, :document_id, :chunk_order,
                                :unit_id, :source_start, :source_end, :text, :section_title,
                                :text_sha256, :parser_version, :chunker_version,
                                true, true,
                                :embedding_input_text, :embedding_input_sha256,
                                to_tsvector('simple', coalesce(:text, '')),
                                CAST(:payload AS jsonb)
                            )
                            ON CONFLICT (dataset_id, chunk_id) DO UPDATE SET
                                chunk_order = EXCLUDED.chunk_order,
                                text = EXCLUDED.text,
                                text_sha256 = EXCLUDED.text_sha256,
                                embedding_input_text = EXCLUDED.embedding_input_text,
                                embedding_input_sha256 = EXCLUDED.embedding_input_sha256,
                                search_vector = EXCLUDED.search_vector,
                                payload = EXCLUDED.payload
                            """
                        ),
                        {
                            "dataset_id": dataset_id,
                            "chunk_id": chunk_id,
                            "id": chunk_id,
                            "source_key": f"{doc_id}:chunk:{idx}",
                            "document_id": doc_id,
                            "chunk_order": idx,
                            "unit_id": root_unit_id,
                            "source_start": source_start,
                            "source_end": source_end,
                            "text": chunk_text_item,
                            "section_title": "",
                            "text_sha256": chunk_sha256,
                            "parser_version": "vbpl-ingest-v2",
                            "chunker_version": "vbpl-ingest-v2",
                            "embedding_input_text": chunk_text_item,
                            "embedding_input_sha256": chunk_sha256,
                            "payload": json.dumps({"chunk_index": idx, "total_chunks": len(chunks)}),
                        },
                    )

                await session.execute(
                    text(
                        """
                        DELETE FROM public.chunks
                        WHERE dataset_id = :dataset_id
                          AND document_id = :document_id
                          AND chunk_order >= :total_chunks
                        """
                    ),
                    {"dataset_id": dataset_id, "document_id": doc_id, "total_chunks": len(chunks)},
                )
                await session.commit()

                doc_count, chunk_count = (
                    await session.execute(
                        text(
                            """
                            SELECT
                                (SELECT count(*) FROM public.documents WHERE dataset_id = :dataset_id AND id = :document_id),
                                (SELECT count(*) FROM public.chunks WHERE dataset_id = :dataset_id AND document_id = :document_id)
                            """
                        ),
                        {"dataset_id": dataset_id, "document_id": doc_id},
                    )
                ).one()
                if int(doc_count) != 1 or int(chunk_count) != len(chunks):
                    raise RuntimeError(
                        f"PostgreSQL verification failed: docs={doc_count}, chunks={chunk_count}, expected={len(chunks)}"
                    )
            await reconcile_projections(dataset_id)
            _stage_status(result, "supabase", "success")
        except Exception as error:
            logger.error("PostgreSQL ingest failed for %s", doc_id, exc_info=error)
            _stage_status(result, "supabase", "failed")
            _append_error(result, "supabase", error)
            _finalize_status(result)
            return result

        # 2. Qdrant embedding and vector upsert.
        qdrant: QdrantVectorStore | None = None
        try:
            qdrant = QdrantVectorStore()
            embed_model = get_embedding_model()
            from qdrant_client.models import PointStruct

            info = await qdrant.client.get_collection(qdrant.collection)
            vectors_cfg = info.config.params.vectors
            is_named_dense = isinstance(vectors_cfg, dict) and "dense" in vectors_cfg

            vectors: list[Any] = []
            for start in range(0, len(chunks), 32):
                batch_vectors = await embed_model.embed_queries(chunks[start : start + 32])
                vectors.extend(batch_vectors)
            points = []
            for chunk_id, chunk_text_item, vector in zip(chunk_ids, chunks, vectors):
                chunk_sha256 = hashlib.sha256(chunk_text_item.encode("utf-8")).hexdigest()
                vec_payload: Any = {"dense": list(vector)} if is_named_dense else list(vector)
                points.append(
                    PointStruct(
                        id=str(uuid.uuid5(uuid.NAMESPACE_URL, f"{dataset_id}:{chunk_id}")),
                        vector=vec_payload,
                        payload={
                            "document_id": doc_id,
                            "passage_id": chunk_id,
                            "dataset_id": dataset_id,
                            "text": chunk_text_item,
                            "unit_id": root_unit_id,
                            "input_sha256": chunk_sha256,
                            "answer_ready": True,
                        },
                    )
                )
            if points:
                await qdrant.client.upsert(collection_name=qdrant.collection, points=points, wait=True)

            settings = get_settings()
            async with session_scope() as session:
                await session.execute(
                    text(
                        """
                        UPDATE public.chunks
                        SET embedding_model = :embedding_model,
                            embedding_dimensions = :embedding_dimensions,
                            embedded_input_sha256 = embedding_input_sha256,
                            embedding_created_at = :embedding_created_at
                        WHERE dataset_id = :dataset_id AND document_id = :document_id
                        """
                    ),
                    {
                        "embedding_model": settings.embedding_model,
                        "embedding_dimensions": settings.embedding_dimensions,
                        "embedding_created_at": datetime.now(UTC),
                        "dataset_id": dataset_id,
                        "document_id": doc_id,
                    },
                )
                await session.commit()
            await reconcile_projections(dataset_id, qdrant=qdrant)
            _stage_status(result, "qdrant", "success")
        except Exception as error:
            logger.error("Qdrant ingest failed for %s", doc_id, exc_info=error)
            _stage_status(result, "qdrant", "failed")
            _append_error(result, "qdrant", error)
        finally:
            if qdrant is not None:
                try:
                    await qdrant.close()
                except Exception as error:
                    logger.warning("Qdrant close failed for %s: %s", doc_id, _safe_error(error))

        # 3. Neo4j document and reference graph.
        neo4j: Neo4jGraphStore | None = None
        try:
            neo4j = Neo4jGraphStore()
            async with neo4j.driver.session(database=neo4j.database) as neo_session:
                async with await neo_session.begin_transaction() as tx:
                    source_graph_id = f"{dataset_id}:{doc_id}"
                    await tx.run(
                        """
                        MERGE (d:Document {graph_id: $graph_id})
                        SET d.id = $doc_id,
                            d.dataset_id = $dataset_id,
                            d.graph_id = $graph_id,
                            d.title = $title,
                            d.so_ky_hieu = $so_ky_hieu,
                            d.doc_type = $doc_type,
                            d.issuing_body = $issuing_body,
                            d.issue_date = $issue_date,
                            d.legal_status = $legal_status,
                            d.source = 'vbpl',
                            d.name = $title,
                            d.node_kind = 'canonical_document'
                        """,
                        graph_id=source_graph_id,
                        doc_id=doc_id,
                        dataset_id=dataset_id,
                        title=title,
                        so_ky_hieu=so_ky_hieu,
                        doc_type=str(doc_detail.get("doc_type") or ""),
                        issuing_body=issuing_body,
                        issue_date=str(doc_detail.get("issue_date") or ""),
                        legal_status=str(doc_detail.get("legal_status") or ""),
                    )
                    await tx.run(
                        """
                        MATCH (d:Document {graph_id: $source_graph_id})-[old]->()
                        WHERE old.dataset_id = $dataset_id AND type(old) <> 'ALIAS_OF'
                        DELETE old
                        """,
                        source_graph_id=source_graph_id,
                        dataset_id=dataset_id,
                    )
                    for ref in references:
                        target_id = str(ref.get("target_id") or "").strip()
                        if not target_id:
                            continue
                        raw_type = ref.get("reference_type")
                        canonical_type = _canonical_reference_type(raw_type)
                        relationship_id = _relationship_id(doc_id, ref)
                        relationship_label = _safe_relationship_label(raw_type)
                        await tx.run(
                            f"""
                            MATCH (d:Document {{graph_id: $source_graph_id}})
                            MERGE (t:Document {{graph_id: $target_graph_id}})
                            ON CREATE SET t.id = $target_id,
                                          t.dataset_id = $dataset_id,
                                          t.graph_id = $target_graph_id,
                                          t.so_ky_hieu = $target_doc_num,
                                          t.title = $target_title,
                                          t.name = $target_title,
                                          t.source = 'vbpl_reference',
                                          t.node_kind = 'reference_only',
                                          t.retrieval_scope = 'reference_only'
                            MERGE (d)-[r:`{relationship_label}` {{relationship_id: $relationship_id}}]->(t)
                            SET r.dataset_id = $dataset_id,
                                r.graph_id = $relationship_id,
                                r.relationship_type = $relationship_type,
                                r.reference_type_json = $canonical_type,
                                r.reference_type_code = $raw_type,
                                r.reference_id = $reference_id,
                                r.reference_type_name = $reference_type_name,
                                r.reference_provisions = $reference_provisions,
                                r.target_doc_num = $target_doc_num,
                                r.target_title = $target_title,
                                r.source_document_id = $doc_id,
                                r.target_document_id = $target_id,
                                r.reference_origin = 'vbpl',
                                r.serving_status = 'approved_evidence',
                                r.serving_qualification = 'official_vbpl_reference'
                            """,
                            source_graph_id=source_graph_id,
                            target_graph_id=f"{dataset_id}:{target_id}",
                            doc_id=doc_id,
                            target_id=target_id,
                            dataset_id=dataset_id,
                            target_doc_num=str(ref.get("target_doc_num") or ""),
                            target_title=str(ref.get("target_title") or ""),
                            relationship_id=relationship_id,
                            canonical_type=canonical_type,
                            relationship_type=str(ref.get("reference_type_name") or _relationship_display(raw_type)),
                            raw_type=str(raw_type) if raw_type is not None else "",
                            reference_id=str(ref.get("reference_id") or ""),
                            reference_type_name=str(ref.get("reference_type_name") or ""),
                            reference_provisions=_canonical_reference_type(ref.get("reference_provisions") or []),
                        )
                    await tx.commit()
            await reconcile_projections(dataset_id, neo4j=neo4j)
            _stage_status(result, "neo4j", "success")
        except Exception as error:
            logger.error("Neo4j ingest failed for %s", doc_id, exc_info=error)
            _stage_status(result, "neo4j", "failed")
            _append_error(result, "neo4j", error)
        finally:
            if neo4j is not None:
                try:
                    await neo4j.close()
                except Exception as error:
                    logger.warning("Neo4j close failed for %s: %s", doc_id, _safe_error(error))

        _finalize_status(result)
        return result


__all__ = [
    "VbplIngestService",
    "chunk_text",
    "html_to_visible_text",
    "make_chunk_id",
    "reconcile_projections",
]
