FROM postgres:17-bookworm@sha256:837bed18782820fe967067cb5328b02b0d9992c1be9a37ee0c9c492cfc03af3b

RUN apt-get update \
    && apt-get install -y --no-install-recommends postgresql-17-hypopg=1.4.5-1.pgdg12+2 \
    && rm -rf /var/lib/apt/lists/*
