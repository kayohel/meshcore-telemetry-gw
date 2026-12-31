FROM python:3.13-slim

WORKDIR /src
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir . && rm -rf /src/*

# The gateway reads config.toml from the working directory: mount it here.
WORKDIR /config
USER 1000:1000

# As PID 1, Python ignores SIGTERM but stops cleanly on SIGINT.
STOPSIGNAL SIGINT
ENTRYPOINT ["meshcore-telemetry-gw"]
