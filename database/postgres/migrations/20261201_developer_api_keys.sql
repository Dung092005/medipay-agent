BEGIN;

CREATE TABLE IF NOT EXISTS public.developer_api_keys (
    key_id text PRIMARY KEY,
    owner_uid text NOT NULL REFERENCES public.users(uid) ON DELETE CASCADE,
    name text NOT NULL CHECK (length(name) BETWEEN 1 AND 80),
    key_prefix text NOT NULL,
    key_hash text NOT NULL UNIQUE,
    key_encrypted text,
    created_at timestamptz NOT NULL DEFAULT now(),
    revoked_at timestamptz,
    last_used_at timestamptz,
    request_count bigint NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS developer_keys_owner_idx
    ON public.developer_api_keys(owner_uid, created_at DESC);

CREATE TABLE IF NOT EXISTS public.developer_api_daily_usage (
    owner_uid text NOT NULL REFERENCES public.users(uid) ON DELETE CASCADE,
    usage_day date NOT NULL,
    requests integer NOT NULL CHECK (requests >= 0),
    PRIMARY KEY (owner_uid, usage_day)
);

ALTER TABLE public.developer_api_keys ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.developer_api_daily_usage ENABLE ROW LEVEL SECURITY;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
        REVOKE ALL ON public.developer_api_keys, public.developer_api_daily_usage FROM anon;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
        REVOKE ALL ON public.developer_api_keys, public.developer_api_daily_usage FROM authenticated;
    END IF;
    REVOKE ALL ON public.developer_api_keys, public.developer_api_daily_usage FROM PUBLIC;

    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'service_role') THEN
        GRANT SELECT, INSERT, UPDATE, DELETE
            ON public.developer_api_keys, public.developer_api_daily_usage
            TO service_role;
        DROP POLICY IF EXISTS developer_keys_service ON public.developer_api_keys;
        CREATE POLICY developer_keys_service ON public.developer_api_keys
            FOR ALL TO service_role USING (true) WITH CHECK (true);
        DROP POLICY IF EXISTS developer_usage_service ON public.developer_api_daily_usage;
        CREATE POLICY developer_usage_service ON public.developer_api_daily_usage
            FOR ALL TO service_role USING (true) WITH CHECK (true);
    END IF;
END $$;

COMMIT;
