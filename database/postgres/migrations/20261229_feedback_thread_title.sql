BEGIN;

ALTER TABLE public.feedback_threads
    ADD COLUMN IF NOT EXISTS title text NOT NULL DEFAULT '';

COMMIT;
