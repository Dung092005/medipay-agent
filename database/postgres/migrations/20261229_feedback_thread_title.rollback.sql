BEGIN;

ALTER TABLE public.feedback_threads
    DROP COLUMN IF EXISTS title;

COMMIT;
