BEGIN;

ALTER TABLE public.developer_api_keys
    ADD COLUMN IF NOT EXISTS key_encrypted text;

COMMIT;
