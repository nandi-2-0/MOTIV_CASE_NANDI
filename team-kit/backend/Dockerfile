FROM python:3.12-slim
WORKDIR /app
COPY backend/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt
COPY backend/*.py ./backend/
COPY backend/data ./backend/data
EXPOSE 8000
CMD ["uvicorn", "backend.main:from_env", "--factory", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
