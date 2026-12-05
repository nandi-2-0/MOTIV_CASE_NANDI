FROM python:3.12-slim
WORKDIR /app
RUN pip install --no-cache-dir uv==0.13.6
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev
COPY motiv ./motiv
ENV MOTIV_DB_PATH=/data/motiv.sqlite3
EXPOSE 8000
CMD ["/app/.venv/bin/python", "-m", "uvicorn", "motiv.api:create_app", "--factory", "--host", "0.0.0.0"]
