-- User-managed MediPay API keys for external programmatic chat access.
-- Keys are stored only as cryptographic hashes; revoked rows are kept for audit.
BEGIN;

CREATE TABLE IF NOT EXISTS public.api_keys (
    key_id uuid PRIMARY KEY,
    owner_uid text NOT NULL REFERENCES public.users(uid) ON DELETE CASCADE,
    name text NOT NULL CHECK (char_length(trim(name)) BETWEEN 1 AND 60),
    key_prefix text NOT NULL,
    key_last4 text NOT NULL CHECK (char_length(key_last4) = 4),
    key_hash text NOT NULL UNIQUE,
    created_at timestamptz NOT NULL DEFAULT now(),
    last_used_at timestamptz,
    revoked_at timestamptz,
    expires_at timestamptz
);

CREATE INDEX IF NOT EXISTS api_keys_owner_active_idx
    ON public.api_keys(owner_uid)
    WHERE revoked_at IS NULL;

CREATE INDEX IF NOT EXISTS api_keys_owner_created_idx
    ON public.api_keys(owner_uid, created_at DESC);

ALTER TABLE public.api_keys ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS service_role_all ON public.api_keys;
CREATE POLICY service_role_all ON public.api_keys
    FOR ALL TO service_role
    USING (true)
    WITH CHECK (true);

DROP POLICY IF EXISTS owner_all ON public.api_keys;
CREATE POLICY owner_all ON public.api_keys
    FOR ALL TO authenticated
    USING (owner_uid = auth.firebase_uid())
    WITH CHECK (owner_uid = auth.firebase_uid());

GRANT SELECT, INSERT, UPDATE, DELETE ON public.api_keys TO authenticated;

COMMIT;
