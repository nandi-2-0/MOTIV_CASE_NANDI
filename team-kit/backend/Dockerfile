FROM python:3.12-slim
WORKDIR /app
COPY backend/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt
COPY backend/ ./backend/
RUN chmod +x backend/entrypoint.sh backend/migrate.sh
EXPOSE 8000
CMD ["./backend/entrypoint.sh"]
