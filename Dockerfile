# The backend image (spec 027): run locally with `docker run` and on Railway. Every
# setting comes from the environment; nothing secret is copied in (.dockerignore).
FROM python:3.15-slim@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d

COPY --from=ghcr.io/astral-sh/uv:0.13.17@sha256:8378047194bd6f361220fb1a9af9cebb3f348ae967f2c7d5997d47fc3dd64fe9 /uv /usr/local/bin/uv

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    PYTHONUNBUFFERED=1 \
    PATH="/app/.venv/bin:$PATH"

WORKDIR /app

# Dependencies first, so a code change does not reinstall them.
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev

# The code, and the commit the deployment wrote, if any (research R5). pyproject.toml
# is named again so the wildcard always matches something: a COPY that matches no file
# fails the build, as it would without BUILD_COMMIT (local and CI builds).
COPY app ./app
COPY pyproject.toml BUILD_COMMIT* ./

RUN useradd --system --no-create-home docentai
USER docentai

# Railway sets PORT; uvicorn reads WEB_CONCURRENCY for its workers. No access log:
# request paths carry ids, and client addresses are personal data (AGENTS.md VI).
# Forwarded headers only give redirects Railway's https scheme; the app never reads the
# client's address.
EXPOSE 8000
CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port \"${PORT:-8000}\" --no-access-log --proxy-headers --forwarded-allow-ips '*'"]
