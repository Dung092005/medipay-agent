BEGIN;

-- Anonymous user feedback threads, messages, and stripped binary attachments.
-- Only HMAC-SHA256(uid, FEEDBACK_HMAC_SECRET) is stored; never store raw UID,
-- email, or original client filenames.

CREATE TABLE IF NOT EXISTS public.feedback_threads (
    thread_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    owner_hash text NOT NULL,
    type text NOT NULL CHECK (type IN ('question', 'feedback')),
    status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'answered')),
    version integer NOT NULL DEFAULT 1 CHECK (version >= 1),
    pending_since timestamptz DEFAULT now(),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS feedback_threads_owner_idx
    ON public.feedback_threads (owner_hash, updated_at DESC);

CREATE INDEX IF NOT EXISTS feedback_threads_admin_queue_idx
    ON public.feedback_threads (status, pending_since ASC, updated_at DESC);

CREATE TABLE IF NOT EXISTS public.feedback_messages (
    message_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    thread_id uuid NOT NULL REFERENCES public.feedback_threads(thread_id) ON DELETE CASCADE,
    sender text NOT NULL CHECK (sender IN ('user', 'admin')),
    content text NOT NULL CHECK (char_length(content) BETWEEN 1 AND 5000),
    created_at timestamptz NOT NULL DEFAULT now(),
    edited_at timestamptz
);

CREATE INDEX IF NOT EXISTS feedback_messages_thread_idx
    ON public.feedback_messages (thread_id, created_at ASC, message_id ASC);

CREATE TABLE IF NOT EXISTS public.feedback_attachments (
    attachment_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    message_id uuid NOT NULL REFERENCES public.feedback_messages(message_id) ON DELETE CASCADE,
    file_name text NOT NULL,
    mime_type text NOT NULL CHECK (mime_type IN ('image/jpeg', 'image/png', 'application/pdf')),
    size_bytes integer NOT NULL CHECK (size_bytes > 0 AND size_bytes <= 5242880),
    data bytea NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS feedback_attachments_message_idx
    ON public.feedback_attachments (message_id, created_at ASC);

ALTER TABLE public.feedback_threads ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.feedback_messages ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.feedback_attachments ENABLE ROW LEVEL SECURITY;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
        REVOKE ALL ON public.feedback_threads, public.feedback_messages, public.feedback_attachments FROM anon;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
        REVOKE ALL ON public.feedback_threads, public.feedback_messages, public.feedback_attachments FROM authenticated;
    END IF;
    REVOKE ALL ON public.feedback_threads, public.feedback_messages, public.feedback_attachments FROM PUBLIC;

    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'service_role') THEN
        GRANT SELECT, INSERT, UPDATE, DELETE
            ON public.feedback_threads, public.feedback_messages, public.feedback_attachments
            TO service_role;
        DROP POLICY IF EXISTS feedback_threads_service ON public.feedback_threads;
        CREATE POLICY feedback_threads_service ON public.feedback_threads
            FOR ALL TO service_role USING (true) WITH CHECK (true);
        DROP POLICY IF EXISTS feedback_messages_service ON public.feedback_messages;
        CREATE POLICY feedback_messages_service ON public.feedback_messages
            FOR ALL TO service_role USING (true) WITH CHECK (true);
        DROP POLICY IF EXISTS feedback_attachments_service ON public.feedback_attachments;
        CREATE POLICY feedback_attachments_service ON public.feedback_attachments
            FOR ALL TO service_role USING (true) WITH CHECK (true);
    END IF;
END $$;

COMMIT;
