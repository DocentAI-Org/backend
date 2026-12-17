<p align="center">
  <img src="docs/images/docentai-logo.png" alt="DocentAI" width="120">
</p>

<p align="center">
  <a href="https://github.com/DocentAI-Org/backend/actions/workflows/ci.yml"><img src="https://github.com/DocentAI-Org/backend/actions/workflows/ci.yml/badge.svg?branch=main" alt="CI"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-Apache--2.0-blue.svg" alt="License"></a>
</p>

# DocentAI Backend

DocentAI is a teacher-guided AI tutor. The teacher uploads and validates the course material; the
tutor answers students **only** from that material, cites the document and section of every answer,
and says plainly when the material does not cover a question. Beyond answering, it gives feedback
on worked exercises, notices recurring mistakes, adapts quizzes to each student, and shows the
teacher where the class is struggling. It works for any subject, from secondary-school maths to
university courses.

This repository is the FastAPI service behind it. The web app is
[`DocentAI-Org/frontend`](https://github.com/DocentAI-Org/frontend).

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/student-chat-dark.png">
  <img src="docs/images/student-chat-light.png" alt="A student asks the course tutor how to solve 2x = 4. The tutor answers from the teacher's material and cites it: equations.md, section 3.2, with a link to the passage. Below, the student's remaining daily messages.">
</picture>

- **Contract**: [`openapi.json`](openapi.json) (committed; the frontend generates its types from
  it). Interactive docs at `http://localhost:8000/docs`.
- **Rules**: [`AGENTS.md`](AGENTS.md), for people and coding agents alike; conventions in
  [`CONTRIBUTING.md`](CONTRIBUTING.md).

## How it works

1. A teacher creates a course and uploads PDF, DOCX or Markdown material. The backend splits it
   into fragments, embeds them (pgvector) and lets the teacher review, include or exclude each
   document.
2. A student asks a question. The backend retrieves the closest validated fragments; if none is
   close enough, the answer says the material does not cover it, with no citations. Otherwise
   the model answers from those fragments only, and every answer carries its sources.
3. The teacher's settings (level, tone, solution policy: direct, hints first, or hints only) shape
   every prompt. Exercise feedback classifies each mistake, and repeated mistakes feed the
   teacher dashboard, the adaptive quizzes and the student's next steps.

## Stack

Python + FastAPI, SQLAlchemy over Supabase Postgres + pgvector, Supabase Auth and Storage, and
one LLM entry point (`app/llm/`) with three providers: Ollama locally, OpenAI or any
OpenAI-compatible API, and Anthropic. The provider and model are chosen per task through `.env`.

## Local development

Prerequisites: Docker, Node.js (for `npx supabase`), `uv`, and Ollama with the default models:

```bash
ollama pull qwen2.5:7b
ollama pull bge-m3
```

Then:

```bash
uv sync
npx supabase start                 # Postgres + pgvector, Auth, Storage; applies migrations
cp .env.example .env               # fill SUPABASE_SERVICE_ROLE_KEY and SUPABASE_JWT_SECRET
npx supabase status -o env         # ...from SERVICE_ROLE_KEY and JWT_SECRET here
uv run uvicorn app.main:app --reload
uv run python scripts/seed_dev.py  # sample data (needs Ollama) + demo access tokens
```

The seed creates four teachers, three class groups (25–30 students each), twelve courses of
several subjects with their material, topics and question bank, and about eight weeks of
student activity dated relative to now, from `scripts/seed_data/` (shared with the frontend's
demo). It signs in as `admin@docentai.local`, `profesora@docentai.local` (Prof. Elena Ruiz) and
`alumno@docentai.local` (Lucas Herrera, at risk in Álgebra); every sample account shares the
password in `scripts/seed_dev.py`. Running it again only prints the tokens;
`--reset` deletes the sample courses and builds them again.

## Checks (same as CI)

```bash
uv run ruff check . && uv run ruff format --check .
uv run pyright
uv run python scripts/export_openapi.py --check   # regenerate without --check after API changes
uv run pytest --cov                               # needs `npx supabase db start`; min. 95 %
uv run pytest -m "not db"                         # unit tests only, no database
```

Tests never call a model provider: they use a deterministic fake (`tests/fakes.py`).

## Layout

| Path | What |
|---|---|
| `app/routers/{admin,teacher,student}` | role-scoped `/v1` routes |
| `app/services/` | business logic (courses, material, retrieval, tutor, allowance…) |
| `app/llm/` | the only place that talks to a model provider |
| `app/prompts/es/` | tutor prompts and fixed texts, outside code |
| `supabase/migrations/` | the database schema, RLS and storage bucket |
| `scripts/` | OpenAPI export/check, seed and its data (`seed_data/`), first admin, deployment health check |
| `Dockerfile`, `railway.json`, `.github/workflows/` | the image, its Railway settings, CI, deployment and operations |

## Changing the model provider

Edit `.env` only (specs/014). A default provider and model, and optionally one per task
(`TUTOR`, `FEEDBACK`, `REVIEW`, `QUESTIONS`), e.g. a cheap model for the chat and a stronger
one for exercise feedback, with embeddings kept on local Ollama:

```env
LLM_PROVIDER=anthropic
LLM_MODEL=claude-haiku-5-5
ANTHROPIC_API_KEY=…
LLM_FEEDBACK_MODEL=claude-sonnet-5-5
LLM_FEEDBACK_EFFORT=low
LLM_EMBEDDING_PROVIDER=ollama
```

Any OpenAI-compatible API (OpenAI, Mistral, vLLM…) is `openai` with its `OPENAI_BASE_URL`.
Anthropic takes no temperature (`LLM_FEEDBACK_TEMPERATURE` only applies to the others) and
has no embeddings. Costs in the interaction log use `LLM_PRICES` per model (current Claude
models are built in).

Embeddings must stay 1024-dimensional (`EMBEDDING_DIMENSIONS`); a different size needs a
migration and re-processing the material. Re-tune `RETRIEVAL_MIN_SIMILARITY` and
`RETRIEVAL_MIN_SIMILARITY_EXERCISES` for a new embedding model.

## Deployment

Two environments run in the cloud, each with its own Supabase project, Railway environment and
GitHub environment of secrets, all in EU regions:

| | staging | production |
|---|---|---|
| Deployed from | `develop`, after every merge | `main`, after every release |
| `ENVIRONMENT` | `staging` | `production` |
| Sample data | by hand (below) | never: the seed refuses it |

On a push to `develop` or `main`, CI runs its checks; if they pass, its `deploy` job
(`.github/workflows/deploy.yml`) does this, in order, stopping at the first failure:

1. Applies pending migrations to that environment's Supabase project
   (`supabase db push`); migrations are never applied by hand.
2. Deploys the image built from the `Dockerfile` to Railway (`railway up`).
3. Waits until `/v1/health` reports `ok` and the commit just deployed
   (`scripts/check_health.py`, up to 5 minutes).

Railway's own check only waits for the new container to answer, so a deployment with a
wrong setting (database, model or Storage not `ok`) is already serving when step 3 fails
the run: then roll back (below) and fix the setting.

Deployments to one environment wait for each other; a running one is never cancelled.
The operations below are not started while a deployment of their environment runs. A run whose commit is no longer the branch's latest
deploys nothing: the newer commit's own run does. The
same image runs locally:

```bash
docker build -t docentai-backend .
docker run --rm -p 8000:8000 --env-file .env -e GIT_COMMIT=$(git rev-parse HEAD) \
  -e SUPABASE_URL=http://host.docker.internal:54321 \
  -e DATABASE_URL=postgresql+psycopg://postgres:postgres@host.docker.internal:54322/postgres \
  -e OLLAMA_BASE_URL=http://host.docker.internal:11434/v1 docentai-backend
```

### Setting up an environment (once)

1. **Supabase**: a project in an EU region (Frankfurt). In Authentication → URL
   Configuration, the site URL and redirect URLs of that environment's frontend. Its
   **session pooler** connection string (Connect → Session pooler, port 5432) is what
   Railway and GitHub use: GitHub runners and Railway reach Supabase over IPv4 only, and
   the direct address is IPv6. The first deployment applies every migration, the Storage
   bucket included.
2. **Railway**: in the project, an environment named like this one, with a service whose
   region is in the EU, deployed from this repository's `Dockerfile` (`railway.json`). A
   public domain for the service, which Railway assigns on its first deployment. A
   **workspace token** (Workspace settings → Tokens), shared by both environments for now:
   Railway gives project tokens, limited to one environment, only to verified accounts.
   Until then the token in staging's GitHub environment also reaches production (a
   workflow changed on `develop` could deploy there or read its variables), so production
   holds no real data until each environment has its own project token; switching needs
   only the secret and the CLI calls.
3. **Railway variables** of the service (not sealed, so the operations below can read
   them):

   | Variable | Value |
   |---|---|
   | `ENVIRONMENT` | `staging` or `production` |
   | `ALLOWED_ORIGINS` | the frontend's URL |
   | `DATABASE_URL` | the session pooler string, as `postgresql+psycopg://…:5432/postgres` |
   | `SUPABASE_URL` | the project's URL |
   | `SUPABASE_SERVICE_ROLE_KEY` | its service role (secret) key |
   | `SUPABASE_JWT_SECRET` | empty: tokens are verified with the project's keys |
   | `LOG_PSEUDONYM_SECRET`, `STUDY_EXPORT_SECRET`, `LLM_CREDENTIALS_KEY` | new random values, never reused across environments |
   | `OPENROUTER_API_KEY` | the server's OpenRouter key |
   | `LLM_PROVIDER`, `LLM_MODEL` | `openrouter` and a model, e.g. a `:free` one |
   | `LLM_EMBEDDING_PROVIDER`, `LLM_EMBEDDING_MODEL` | `openrouter` and `baai/bge-m3` |

   Embeddings are never free on OpenRouter: `baai/bge-m3` needs credit on the account. Until
   there is some, staging may use Gemini's free embeddings instead, without code changes:
   `LLM_EMBEDDING_PROVIDER=openai`, `LLM_EMBEDDING_MODEL=gemini-embedding-001`,
   `OPENAI_BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai` and
   `OPENAI_API_KEY` a Google AI Studio key. Its free tier may use what it receives, which is
   acceptable only for staging's sample data, never for production; and its retrieval is not
   tuned like `bge-m3`'s. A free chat model can also be rate-limited by its provider for a
   while: the tutor then answers 503 until it is lifted.

4. **GitHub environment** (Settings → Environments) named like this one, with its
   deployment branch limited to `develop` (staging) or `main` (production), so no other
   branch can use its secrets:

   | Name | Kind | Value |
   |---|---|---|
   | `SUPABASE_DB_URL` | secret | the session pooler string, as `postgresql://…:5432/postgres` |
   | `RAILWAY_API_TOKEN` | secret | the Railway workspace token |
   | `ADMIN_PASSWORD` | secret | the first admin's initial password |
   | `SEED_PASSWORD` | secret | staging only: the sample accounts' password |
   | `RAILWAY_PROJECT_ID` | variable | the Railway project's ID (Project settings → General) |
   | `RAILWAY_SERVICE` | variable | the Railway service's name |
   | `BACKEND_URL` | variable | the service's public URL |
   | `ADMIN_EMAIL` | variable | the first admin's email |

5. **First admin**: Actions → Operations → Run workflow, from the environment's branch,
   with `first-admin`. It creates one admin with `ADMIN_EMAIL` and `ADMIN_PASSWORD`; that
   admin creates teachers and students in the app and changes the password. If a run
   stops halfway, the account is left as a student and later runs refuse it: delete it in
   Supabase (Authentication → Users) and run again.
6. **Sample data** (staging only): the same workflow with `seed` (or `seed-reset`, which
   builds it again, e.g. after a run stopped by the model provider's daily limit). Every
   sample account it creates gets `SEED_PASSWORD` (existing ones keep theirs), the sample
   admin `admin@docentai.local` included: share it only with people who may act as admin
   on staging.

No secret value goes in this repository, the image or a log.

### Deploying by hand

Only when the workflow cannot run (a first setup, or the workflow itself broken), and only
from an up-to-date `develop` or `main`: the migrations applied are the committed ones, as
the workflow would apply them. With the environment's values in the shell
(`RAILWAY_API_TOKEN` among them):

```bash
supabase db push --db-url "$SUPABASE_DB_URL"
git rev-parse HEAD > BUILD_COMMIT
npx @railway/cli@5.90.4 up --ci --project "$RAILWAY_PROJECT_ID" --environment staging --service "$RAILWAY_SERVICE"
rm BUILD_COMMIT
uv run python scripts/check_health.py "$BACKEND_URL" "$(git rev-parse HEAD)"
```

### Rolling back

- **The backend**: in Railway, the service's Deployments, the last good one → Redeploy. It
  serves again in a minute or two; `/v1/health` shows its commit.
- **A migration** is never undone by hand: a new migration reverses it, through a pull
  request like any other change. Roll the backend back first if the new code needs the
  migration.

## Use of Generative AI

DocentAI is developed with AI coding agents, mostly Claude, under the guidance of the team. The
specifications, agent configuration and evaluation tools live in a separate repository and evolve
with the project; they are not a validated methodology for agentic software development.

Every change goes through AI code review and the checks above: linting, type checking, the
OpenAPI contract check and tests with a minimum of 95 % coverage, plus CodeQL on every pull
request. Even so, the code may contain the usual issues of AI-generated code, and bugs that will
be fixed as they are found.

## Disclaimer

DocentAI is a research prototype under development, not a commercial product. It is provided
"as is", without warranty of any kind, as stated in its [license](LICENSE). Its answers come from a
language model and can be wrong even when they cite the material; teachers remain responsible
for the material they validate and for how the tutor is used in their courses. Never load real
student data into a development or test environment.

## Acknowledgements

<a href="https://imfahe.org"><img src="docs/images/imfahe-logo.webp" alt="IMFAHE" width="160" align="right"></a>

DocentAI is funded by the [IMFAHE Foundation](https://imfahe.org) (International Mentoring
Foundation for the Advancement of Higher Education) through the IMFAHE Global Idea Competition –
Shark Tank 2026. *Proyecto financiado por la Fundación IMFAHE.*

DocentAI runs on open models and open-source software, among them [Ollama](https://ollama.com),
[Qwen](https://github.com/QwenLM), [BGE-M3](https://huggingface.co/BAAI/bge-m3),
[Supabase](https://supabase.com), [pgvector](https://github.com/pgvector/pgvector) and
[FastAPI](https://fastapi.tiangolo.com). We thank everyone who builds and maintains them.

## Team

| Member | Area |
|---|---|
| Miguel Romero | Product and development |
| Denisa-Andreea Constantinescu | Infrastructure and security |
| Génesis M. De León | Pedagogy |
| Laura M. Ezama | Study design and ethics |
| Mariano Soler | Finance and sustainability |

## License

Apache License, Version 2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE). The IMFAHE logo is a
trademark of the IMFAHE Foundation and is not covered by this license.
