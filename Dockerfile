# VocApp web image — serves the FastAPI backend + static frontend.
# The SQLite database is NOT baked in: mount the repo (or a data dir) at /data
# so the container shares the exact same vocabulary.db as the desktop GUI.
FROM python:3.12-slim

WORKDIR /app

COPY requirements-web.txt ./
RUN pip install --no-cache-dir -r requirements-web.txt

COPY vocapp_web.py ./
COPY vocapp_core ./vocapp_core
COPY web_static ./web_static
COPY fonts ./fonts

# vocapp_core resolves DB/backup/ornagai paths from VOCAPP_DATA_DIR.
ENV VOCAPP_DATA_DIR=/data
EXPOSE 8000

CMD ["uvicorn", "vocapp_web:app", "--host", "0.0.0.0", "--port", "8000"]
