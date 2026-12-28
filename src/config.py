from __future__ import annotations

import json
import os
from functools import lru_cache
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "MediPay Agent"
    app_env: Literal["development", "production", "test"] = "development"
    app_port: int = Field(default=8000, ge=1, le=65535)
    app_host: str = "0.0.0.0"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    cors_origins: str = "http://localhost:3000,http://127.0.0.1:3000"
    max_request_body_bytes: int = Field(default=131_072, ge=1_024, le=4_194_304)
    rate_limit_requests: int = Field(default=60, ge=1, le=10_000)
    rate_limit_window_seconds: int = Field(default=60, ge=1, le=86_400)
    rate_limit_redis_url: str = ""
    redis_url: str = ""
    redis_cache_ttl_seconds: int = Field(default=300, ge=10, le=86_400)
    redis_socket_timeout_seconds: float = Field(default=1.5, gt=0.1, le=10.0)
    cost_quota_units: int = Field(default=100_000, ge=1_000, le=10_000_000)
    cost_quota_window_seconds: int = Field(default=86_400, ge=60, le=31_536_000)
    metrics_token: str = ""
    allow_guest_access: bool = False

    llm_provider: str = "google"
    model_name: str = "gemini-3-flash-preview"
    openai_api_key: str = ""
    # OpenAI-compatible base URL (OpenRouter local default; leave empty for OpenAI).
    openai_base_url: str = "https://openrouter.ai/api/v1"

    # Google Cloud / Vertex AI Settings
    google_project_id: str = "project-3b0c96e7-a43e-4f65-8bd"
    google_location: str = "global"
    google_api_key: str = ""

    llm_temperature: float = Field(default=0.2, ge=0.0, le=2.0)
    llm_timeout_seconds: float = Field(default=45.0, gt=0)
    llm_max_output_tokens: int = Field(default=4000, ge=64, le=16_384)
    query_rewrite_max_tokens: int = Field(default=180, ge=64, le=512)
    query_rewrite_timeout_seconds: float = Field(default=10.0, gt=0, le=30)
    embedding_provider: str = "openrouter"
    embedding_model: str = "openai/text-embedding-3-small"
    embedding_dimensions: int = Field(default=1536, ge=1)
    embedding_api_key: str = ""

    database_url: str = ""
    # Explicit runtime alias for managed deployments. DATABASE_URL remains a
    # compatibility alias for local/dev tooling.
    runtime_database_url: str = ""
    supabase_url: str = ""
    supabase_anon_key: str = ""
    db_pool_size: int = Field(default=5, ge=1)
    db_max_overflow: int = Field(default=10, ge=0)
    db_pool_timeout: int = Field(default=30, ge=1)
    db_pool_recycle: int = Field(default=1800, ge=60)

    neo4j_uri: str = ""
    neo4j_username: str = "neo4j"
    neo4j_password: str = ""
    neo4j_database: str = "neo4j"

    qdrant_url: str = ""
    qdrant_api_key: str = ""
    qdrant_collection: str = "medical_legal_active"
    qdrant_timeout_seconds: float = Field(default=30.0, gt=0)
    retrieval_timeout_seconds: float = Field(default=45.0, gt=0)
    provider_concurrency: int = Field(default=8, ge=1, le=64)
    provider_circuit_failure_threshold: int = Field(default=3, ge=1, le=20)
    provider_circuit_cooldown_seconds: float = Field(default=30.0, ge=1, le=600)

    retrieval_top_k: int = Field(default=5, ge=1, le=50)
    # Candidate pool is intentionally wider than the final evidence pack: a
    # lexical/coverage re-ranker needs enough semantic candidates to recover
    # an operative clause from a broad document-level embedding match.
    retrieval_candidate_k: int = Field(default=60, ge=10, le=200)
    semantic_similarity_threshold: float = Field(default=0.25, ge=0.0, le=1.0)
    query_rewrite_enabled: bool = False
    graph_hops: int = Field(default=1, ge=0, le=5)
    graph_neighbor_limit: int = Field(default=20, ge=1, le=100)
    graph_evidence_limit: int = Field(default=10, ge=1, le=100)
    max_llm_evidence: int = Field(default=12, ge=1, le=100)
    max_citations: int = Field(default=12, ge=1, le=50)
    max_chunks_per_document: int = Field(default=4, ge=1, le=20)
    max_context_chars: int = Field(default=100_000, ge=1_000, le=200_000)
    max_context_tokens: int = Field(default=32_000, ge=512, le=64_000)
    chunk_size: int = Field(default=800, ge=100)
    chunk_overlap: int = Field(default=120, ge=0)

    langfuse_public_key: str = ""
    langfuse_secret_key: str = ""
    langfuse_host: str = ""
    langfuse_base_url: str = ""

    # Firebase Admin SDK & token verification
    firebase_service_account_json: str = ""
    firebase_project_id: str = "ai-thuc-chien-880e1"
    # Audience(s) for the web client's direct Google sign-in fallback (comma-separated).
    google_client_id: str = (
        "325810411037-k8dn6iejobhf3da52fbrram55ndbt0t0.apps.googleusercontent.com,"
        "419992923844-mfdcpr3l6bm4rs7bmd57m8lq7jr8lvgs.apps.googleusercontent.com"
    )

    # Developer API keys (OpenAI/Gemini-style programmatic access)
    api_key_hash_pepper: str = ""
    developer_key_limit: int = Field(default=5, ge=1, le=50)
    developer_daily_limit: int = Field(default=100, ge=1, le=100_000)
    developer_global_daily_limit: int = Field(default=500, ge=0, le=1_000_000)

    # Anonymous user feedback
    feedback_hmac_secret: str = ""
    feedback_max_upload_bytes: int = Field(default=20_971_520, ge=1_048_576, le=33_554_432)
    feedback_local_dev_mode: bool = False

    # VBPL auto-update discovery, session cache, and scheduled ingest
    vbpl_discovery_ttl_seconds: int = Field(default=604_800, ge=60, le=2_592_000)
    vbpl_session_ttl_seconds: int = Field(default=43_200, ge=300, le=604_800)
    vbpl_sync_ttl_seconds: int = Field(default=3_600, ge=60, le=86_400)
    vbpl_daily_auto_ingest_limit: int = Field(default=5, ge=1, le=20)
    vbpl_sync_token: str = ""

    @property
    def embeddings_configured(self) -> bool:
        return bool(self.embedding_provider and self.embedding_model and (self.openai_api_key or self.embedding_api_key))

    @property
    def llm_configured(self) -> bool:
        provider = self.llm_provider.casefold()
        if provider in {"google", "vertexai", "gemini"}:
            return bool(self.model_name and self.google_project_id)
        return provider in {"openai", "openrouter"} and bool(
            self.model_name and self.openai_api_key
        )

    @property
    def database_configured(self) -> bool:
        return bool(self.effective_database_url)

    @property
    def effective_database_url(self) -> str:
        return self.runtime_database_url or self.database_url

    @property
    def effective_redis_url(self) -> str:
        return (self.redis_url or self.rate_limit_redis_url).strip()

    @property
    def feedback_dev_bypass_active(self) -> bool:
        return self.app_env == "development" and self.feedback_local_dev_mode

    @property
    def langfuse_configured(self) -> bool:
        return bool(
            self.langfuse_public_key
            and self.langfuse_secret_key
            and (self.langfuse_base_url or self.langfuse_host)
        )

    def validate_chunk_settings(self) -> None:
        if self.chunk_overlap >= self.chunk_size:
            raise ValueError("CHUNK_OVERLAP must be smaller than CHUNK_SIZE")

    def validate_production_contract(self) -> None:
        """Fail closed before traffic if a managed deployment is incomplete."""
        if self.app_env != "production":
            return
        missing: list[str] = []
        if self.feedback_local_dev_mode:
            missing.append("FEEDBACK_LOCAL_DEV_MODE must be false in production")
        required_values = {
            "RUNTIME_DATABASE_URL/DATABASE_URL": self.effective_database_url,
            "QDRANT_URL": self.qdrant_url,
            "QDRANT_API_KEY": self.qdrant_api_key,
            "NEO4J_URI": self.neo4j_uri,
            "NEO4J_PASSWORD": self.neo4j_password,
            "MODEL_NAME": self.model_name,
            "METRICS_TOKEN": self.metrics_token,
        }
        if self.llm_provider.casefold() not in {"google", "vertexai", "gemini"}:
            required_values["OPENAI_API_KEY"] = self.openai_api_key
        missing.extend(name for name, value in required_values.items() if not str(value).strip())
        firebase_json = self.firebase_service_account_json.strip()
        has_token_verifier = bool(
            os.getenv("GOOGLE_APPLICATION_CREDENTIALS", "").strip()
            or os.getenv("GOOGLE_CLIENT_ID", "").strip()
            or os.getenv("FIREBASE_PROJECT_ID", "").strip()
        )
        if not self.allow_guest_access:
            if not firebase_json and not has_token_verifier:
                missing.append(
                    "FIREBASE_SERVICE_ACCOUNT_JSON/GOOGLE_APPLICATION_CREDENTIALS or GOOGLE_CLIENT_ID/FIREBASE_PROJECT_ID"
                )
            elif firebase_json:
                try:
                    service_account = json.loads(firebase_json)
                except json.JSONDecodeError:
                    service_account = None
                if not isinstance(service_account, dict) or not all(
                    str(service_account.get(field, "")).strip()
                    for field in ("type", "project_id", "client_email", "private_key")
                ):
                    missing.append("FIREBASE_SERVICE_ACCOUNT_JSON (valid service-account JSON)")
        origins = [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]
        if not origins or "*" in origins:
            missing.append("CORS_ORIGINS (explicit origins required)")
        if missing:
            raise ValueError("Production configuration incomplete: " + ", ".join(missing))


@lru_cache
def get_settings() -> Settings:
    return Settings()
