FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app

WORKDIR /app

COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

COPY app/finmid /app/finmid
COPY entrypoint.sh /app/entrypoint.sh
RUN mkdir -p /app/output && chmod +x /app/entrypoint.sh

ENV FINMID_PG_DSN=postgresql://finmid:finmid_local_dev@postgres:5432/finmid \
    FINMID_REDIS_URL=redis://redis:6379/0 \
    FINMID_REPORT_PATH=/app/output/recovery_report.json \
    FINMID_AUTOSEED=1 \
    FINMID_ACTOR=recovery-agent

EXPOSE 8000
CMD ["/app/entrypoint.sh"]
