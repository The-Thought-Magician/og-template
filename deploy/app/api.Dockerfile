# The API, the worker, our queue server and the migrations. Built by app/platforms/deploys/compose.py
# from `git archive`, so no .env file can reach the image.
# python:3.13-slim, pinned by digest.
FROM python@sha256:8ecf205d1da0963036b80808e1d91b2a92c6eb305ecf9e663b5b4934e33d0f1f
ENV PYTHONUNBUFFERED=1 UV_PROJECT_ENVIRONMENT=/opt/venv PATH=/opt/venv/bin:$PATH
RUN pip install --no-cache-dir uv==0.12.7
WORKDIR /app
COPY api/pyproject.toml api/uv.lock ./
RUN uv sync --locked --no-dev --no-install-project --no-cache
COPY api/ ./
USER 65534
CMD ["sh", "-c", "exec uvicorn app.main:create_app --factory --host 127.0.0.1 --port $API_PORT"]
