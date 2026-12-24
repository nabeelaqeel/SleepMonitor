# Sleep Monitor — ONE image for the Python services
# (api, ingest, publisher, echo + the AI recommendation demo module — compose
# assigns the command per service).
#
# Built from the repo root after each `git pull` — layer caching means
# nothing rebuilds unless code/requirements actually changed. No registry:
# the image is built on the server itself (one-host deployment, runbook §6.1).
#
# Base per project standard: Python 3.12 (matches the previous host venv)

FROM python:3.12-slim

WORKDIR /app

# Dependencies first (largest cacheable layer):
COPY api/requirements.txt api/requirements.txt
COPY ingest/requirements.txt ingest/requirements.txt
COPY publisher/requirements.txt publisher/requirements.txt
COPY ai/requirements.txt ai/requirements.txt
RUN pip install --no-cache-dir \
    -r api/requirements.txt \
    -r ingest/requirements.txt \
    -r publisher/requirements.txt \
    -r ai/requirements.txt

# Then the code:
COPY api/ api/
COPY ingest/ ingest/
COPY publisher/ publisher/
# ai/ (classifier + tracked trained model) backs the always-on ai-demo
# service, so the model ships in the image and is verified at build time.
COPY ai/ ai/
# Fail the build loudly if the tracked model or config is missing/unloadable.
RUN python -c "from ai.classifier import load; from ai.config import load_config; assert load().feature_names; load_config()"

# The publisher reads the demo CSV at runtime (CSV_PATH env var):
COPY data/sleep_data_realistic.csv data/sleep_data_realistic.csv

# Container logs stream straight to stdout (visible via docker logs):
ENV PYTHONUNBUFFERED=1
