# SPDX-License-Identifier: 0BSD
# Container image for the UB3BIJ RT-950 Pro Emulator (Renode 1.17.1 + Python 3.11).
#
# Build:
#   docker build -t rt950-emu .
# Run (mount your own firmware folder into /app/work):
#   docker run --rm -p 8950:8950 -v "$(pwd)/work:/app/work" rt950-emu work/hiram-tx/mcu.bin --host 0.0.0.0
FROM python:3.11-slim

ARG RENODE_VERSION=1.17.1
RUN apt-get update && apt-get install -y --no-install-recommends \
        curl ca-certificates libicu-dev \
    && rm -rf /var/lib/apt/lists/* \
    && mkdir -p /opt/renode \
    && curl -fsSL "https://github.com/renode/renode/releases/download/v${RENODE_VERSION}/renode-${RENODE_VERSION}.linux-portable-dotnet.tar.gz" \
        | tar -xz -C /opt/renode --strip-components=1

RUN pip install --no-cache-dir pillow numpy scipy

WORKDIR /app
COPY emu/ ./emu/
COPY tools/ ./tools/
COPY docs/ ./docs/
COPY ref/at32f403a.svd ./ref/at32f403a.svd
COPY start-webui.sh README.md LICENSE ./
RUN chmod +x /app/start-webui.sh && python3 tools/check_smoke.py

ENV RENODE=/opt/renode/renode
EXPOSE 8950 9950
ENTRYPOINT ["/app/start-webui.sh"]
