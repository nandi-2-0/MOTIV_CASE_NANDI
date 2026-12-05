FROM python:3.12-slim
WORKDIR /app
COPY backend/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt
COPY backend/ ./backend/
RUN chmod -R u=rwX,go=rX backend \
    && chmod 0755 backend/entrypoint.sh backend/migrate.sh
RUN groupadd --system motiv && useradd --system --gid motiv --home-dir /app motiv
ENV PYTHONDONTWRITEBYTECODE=1
USER motiv
EXPOSE 8000
CMD ["./backend/entrypoint.sh"]
