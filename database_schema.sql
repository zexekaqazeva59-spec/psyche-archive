-- ============================================================================
-- PSYCHE ARCHIVE - SUPABASE POSTGRESQL SCHEMA
-- Run this once in your NEW Supabase project's SQL Editor.
-- ============================================================================

CREATE EXTENSION IF NOT EXISTS "pgcrypto";

-- 1. Dashboard / Global Settings
CREATE TABLE IF NOT EXISTS public.dashboard_settings (
    key TEXT PRIMARY KEY,
    value JSONB NOT NULL DEFAULT '{}'::jsonb,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

INSERT INTO public.dashboard_settings (key, value)
VALUES
    ('brand', '{"name": "Psyche Archive", "niche": "Dark Psychology & Human Behavior", "faceless": true}'::jsonb),
    ('schedule', '{"asia_shorts": "06:17 UTC -> 11:30 UTC", "west_shorts": "14:17 UTC -> 19:30 UTC", "night_mega": "21:17 UTC -> 02:30 UTC"}'::jsonb)
ON CONFLICT (key) DO NOTHING;

-- 2. Used Topics (Anti-Duplicate)
CREATE TABLE IF NOT EXISTS public.used_topics (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    topic TEXT NOT NULL,
    normalized_topic TEXT NOT NULL UNIQUE,
    mode TEXT NOT NULL DEFAULT 'short',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_used_topics_created_at ON public.used_topics (created_at DESC);

-- 3. Generated & Published Videos
CREATE TABLE IF NOT EXISTS public.videos (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    topic TEXT NOT NULL,
    language TEXT NOT NULL,
    mode TEXT NOT NULL,
    title TEXT NOT NULL,
    description TEXT,
    tags JSONB DEFAULT '[]'::jsonb,
    duration_seconds NUMERIC(8, 2) DEFAULT 0,
    youtube_video_id TEXT,
    youtube_url TEXT,
    facebook_video_id TEXT,
    facebook_url TEXT,
    publish_at TIMESTAMPTZ,
    status TEXT NOT NULL DEFAULT 'generated',
    error_message TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_videos_lang_created ON public.videos (language, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_videos_status ON public.videos (status);

-- 4. Used Media IDs (Pixabay Anti-Duplicate)
CREATE TABLE IF NOT EXISTS public.used_media_ids (
    media_id TEXT PRIMARY KEY,
    source TEXT NOT NULL DEFAULT 'pixabay',
    query TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 5. Distributed Job Locks (Prevent concurrent duplicate runs)
CREATE TABLE IF NOT EXISTS public.job_locks (
    lock_key TEXT PRIMARY KEY,
    owner TEXT NOT NULL,
    expires_at TIMESTAMPTZ NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 6. Activity Logs
CREATE TABLE IF NOT EXISTS public.activity_logs (
    id BIGSERIAL PRIMARY KEY,
    level TEXT NOT NULL DEFAULT 'INFO',
    component TEXT NOT NULL,
    message TEXT NOT NULL,
    meta JSONB DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_activity_logs_created ON public.activity_logs (created_at DESC);

-- 7. Storage Bucket for optional thumbnails/artifacts
INSERT INTO storage.buckets (id, name, public)
VALUES ('psyche-media', 'psyche-media', true)
ON CONFLICT (id) DO NOTHING;

-- 8. Explicit Grants for service_role (required for sb_secret_ / RLS-enabled projects)
GRANT USAGE ON SCHEMA public TO service_role;
GRANT ALL PRIVILEGES ON ALL TABLES IN SCHEMA public TO service_role;
GRANT ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA public TO service_role;
