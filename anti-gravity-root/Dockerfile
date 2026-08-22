# ApexForge Anti-Gravity Terminus -- production image (multi-stage)
# Stage 1: build the Rust kernel (std-only crate, releases a static binary)
FROM rust:1.81-slim AS rust-build
WORKDIR /src
COPY kernel ./kernel
RUN cd kernel && cargo build --release && \
    cp target/release/anti-gravity-kernel /usr/local/bin/anti-gravity-kernel

# Stage 2: runtime (zero Python deps; stdlib only)
FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 \
    AG_ROOT=/app \
    PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
COPY . .
RUN chmod +x scripts/*.sh scripts/*.py && \
    mkdir -p workspaces/project-specific research/validation-logs
EXPOSE 8765
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8765/healthz', timeout=4)"
CMD ["python", "scripts/serve-terminus.py", "--port", "8765", "--host", "0.0.0.0"]
