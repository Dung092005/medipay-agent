BEGIN;

DROP TABLE IF EXISTS public.vbpl_ingest_stages;
DROP TABLE IF EXISTS public.vbpl_ingest_items;
DROP TABLE IF EXISTS public.vbpl_ingest_jobs;
DROP FUNCTION IF EXISTS public.update_vbpl_job_updated_at();

COMMIT;
