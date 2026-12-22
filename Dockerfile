FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    BILLING_DATA_DIR=/data

WORKDIR /app
COPY pyproject.toml README.md ./
COPY billing_app ./billing_app
COPY wsgi.py ./wsgi.py

RUN pip install --no-cache-dir ".[deploy]" \
    && addgroup --system billing \
    && adduser --system --ingroup billing --home /app billing \
    && mkdir -p /data \
    && chown -R billing:billing /app /data

USER billing
EXPOSE 8000

CMD ["gunicorn", "--workers", "1", "--threads", "8", "--bind", "0.0.0.0:8000", "wsgi:app"]
