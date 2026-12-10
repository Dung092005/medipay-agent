-- Remove decryptable API key storage; enforce one-time secret reveal only.
BEGIN;

UPDATE public.developer_api_keys
SET key_encrypted = NULL
WHERE key_encrypted IS NOT NULL;

ALTER TABLE public.developer_api_keys
    DROP COLUMN IF EXISTS key_encrypted;

COMMIT;
