FROM python:3.12-slim

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY sensibo_dashboard.py sensibo_api.py dashboard_config.py dashboard_history.py dashboard_http.py dashboard_climate.py dashboard_supervisor.py ./
COPY web ./web

ENV HOME=/data \
    PYTHONUNBUFFERED=1
USER 10001:10001
CMD ["python", "dashboard_supervisor.py"]
