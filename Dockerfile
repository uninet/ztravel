FROM python:3.12-slim-bookworm

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

RUN apt-get update \
 && apt-get install -y --no-install-recommends nodejs \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY config ./config
COPY web ./web
COPY travel-itinerary-planner ./skills/travel-itinerary-planner

RUN groupadd --system dshapi \
 && useradd --system --gid dshapi --create-home dshapi \
 && mkdir -p /data/dsh-home /data/workspace \
 && chown -R dshapi:dshapi /app /data

USER dshapi

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
