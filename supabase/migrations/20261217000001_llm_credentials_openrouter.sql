-- OpenRouter keys stored in the app (specs/026): a provider of its own, at the server's
-- OPENROUTER_BASE_URL, so no base_url. RLS on the table is unchanged.

alter table public.llm_credentials
  drop constraint llm_credentials_provider_check,
  add constraint llm_credentials_provider_check
    check (provider in ('openai', 'anthropic', 'openai_compatible', 'openrouter'));
