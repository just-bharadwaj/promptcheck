# Packages the eval runner, the golden dataset, the prompts and the reporting
# layer into one image. Everything environment-specific — API key, Slack
# webhook, thresholds — arrives at run time, so the same image is what runs in
# CI, in a nightly job, and on a laptop reproducing a failure.

FROM python:3.11-slim AS base

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# Dependencies first: they change far less often than prompts or the dataset,
# so an edit to a prompt file rebuilds one thin layer rather than all of them.
COPY pyproject.toml README.md ./
COPY src/ ./src/
RUN pip install --no-cache-dir -e ".[openai]"

COPY prompts/ ./prompts/
COPY data/golden/ ./data/golden/
COPY config/ ./config/
COPY scripts/ ./scripts/

# Written to at run time: SQLite index, run JSON, generated reports.
RUN mkdir -p /app/data/runs /app/out && \
    useradd --create-home --uid 10001 mrd && \
    chown -R mrd:mrd /app
USER mrd

VOLUME ["/app/data/runs", "/app/out"]

# Configuration, all optional except the API key for a live run:
#   OPENAI_API_KEY     required for --provider openai
#   SLACK_WEBHOOK_URL  enables --slack
#   REPORT_BASE_URL    where the published report can be reached, for links
#   MRD_CONFIG         path to an alternative thresholds.yaml

# Fails the build if the packaged dataset or prompts are invalid — an image
# that cannot validate its own artifacts should never reach a registry.
RUN mrd validate

ENTRYPOINT ["mrd"]
CMD ["run", "--provider", "simulated", "--report", "/app/out/report.html"]
