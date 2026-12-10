BEGIN;
REVOKE ALL ON public.api_keys FROM authenticated;
DROP POLICY IF EXISTS owner_all ON public.api_keys;
DROP POLICY IF EXISTS service_role_all ON public.api_keys;
ALTER TABLE IF EXISTS public.api_keys DISABLE ROW LEVEL SECURITY;
DROP INDEX IF EXISTS public.api_keys_owner_created_idx;
DROP INDEX IF EXISTS public.api_keys_owner_active_idx;
DROP TABLE IF EXISTS public.api_keys;
COMMIT;
