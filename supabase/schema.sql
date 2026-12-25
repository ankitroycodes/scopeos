-- ScopeOS — Supabase / PostgreSQL schema
-- Run this once in the Supabase SQL editor (or `supabase db push`).
--
-- The FastAPI backend talks to these tables through the PostgREST API using the
-- service-role key. The service-role key bypasses Row Level Security, so RLS is
-- enabled with NO public policies: the anon/public API key cannot read or write
-- any of these tables. Never expose the service-role key to the browser.

create extension if not exists "pgcrypto";

-- ---------------------------------------------------------------------------
-- cached_repos — repository metadata + docs cache (TTL enforced by backend)
-- ---------------------------------------------------------------------------
create table if not exists public.cached_repos (
    repo_full_name text primary key,
    data jsonb not null default '{}'::jsonb,
    fetched_at timestamptz not null default now(),
    pushed_at timestamptz,
    stars integer not null default 0
);

create index if not exists cached_repos_fetched_at_idx on public.cached_repos (fetched_at desc);

-- ---------------------------------------------------------------------------
-- saved_issues — bookmarks keyed by the browser's device UUID (X-Client-Id)
-- ---------------------------------------------------------------------------
create table if not exists public.saved_issues (
    id uuid primary key default gen_random_uuid(),
    client_id text not null,
    repo_full_name text not null,
    issue_number integer not null,
    issue_url text not null,
    title text not null,
    fit_score integer not null default 0 check (fit_score between 0 and 100),
    data jsonb not null,
    created_at timestamptz not null default now(),
    unique (client_id, issue_url)
);

create index if not exists saved_issues_client_created_idx on public.saved_issues (client_id, created_at desc);

-- ---------------------------------------------------------------------------
-- issue_feedback — permanent done / not_interested decisions per client.
-- decision_key is the deterministic issue identity (repo#number) or repo key
-- (repo:owner/name), so an issue stays hidden across scans even when its URL
-- or query string changes.
-- ---------------------------------------------------------------------------
create table if not exists public.issue_feedback (
    id uuid primary key default gen_random_uuid(),
    client_id text not null,
    target_type text not null default 'issue' check (target_type in ('issue', 'repo')),
    state text not null check (state in ('done', 'not_interested')),
    decision_key text not null,
    repo_full_name text not null default '',
    issue_number integer,
    issue_url text,
    title text not null default '',
    data jsonb not null default '{}'::jsonb,
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now(),
    unique (client_id, decision_key)
);

create index if not exists issue_feedback_client_updated_idx on public.issue_feedback (client_id, updated_at desc);
create index if not exists issue_feedback_client_target_idx on public.issue_feedback (client_id, target_type, state);

-- ---------------------------------------------------------------------------
-- scan_history — one row per completed scan, with the full ScanResult payload
-- ---------------------------------------------------------------------------
create table if not exists public.scan_history (
    id uuid primary key,
    client_id text not null,
    handle text,
    skills jsonb not null default '[]'::jsonb,
    status text not null default 'done',
    top_score integer not null default 0,
    issue_count integer not null default 0,
    repo_count integer not null default 0,
    duration_seconds double precision not null default 0,
    result jsonb,
    created_at timestamptz not null default now()
);

create index if not exists scan_history_client_created_idx on public.scan_history (client_id, created_at desc);

-- ---------------------------------------------------------------------------
-- Row Level Security: locked down by default. Only the service-role key
-- (used server-side by the backend) can access these tables.
-- ---------------------------------------------------------------------------
alter table public.cached_repos enable row level security;
alter table public.saved_issues enable row level security;
alter table public.issue_feedback enable row level security;
alter table public.scan_history enable row level security;

-- Optional housekeeping: delete cached repos older than 30 days.
-- select cron.schedule('purge-old-repo-cache', '0 3 * * *',
--   $$delete from public.cached_repos where fetched_at < now() - interval '30 days'$$);
