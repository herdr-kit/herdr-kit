# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

# A throwaway machine for the end-to-end scenarios (scripts/e2e.sh): real Herdr and mise, pinned by version and
# checksum, zsh and bash. Each scenario gets its own HOME, so it starts like a new computer.
FROM debian:12-slim

RUN apt-get update && apt-get install -y --no-install-recommends \
        bash ca-certificates curl git procps python3 python3-pytest zsh \
    && rm -rf /var/lib/apt/lists/*

ARG TARGETARCH
ARG HERDR_VERSION=0.9.3
ARG HERDR_SHA256_AMD64=18a8dc65f1c2fa485884344356dea1cfd911c6f06cf46fa78e193f4087f4dba7
ARG HERDR_SHA256_ARM64=4de7aa3e25678812e92960de64f7c2aaa1bca1f0f80a3c5e559837e231e1f5c0
ARG MISE_VERSION=2026.10.8
ARG MISE_SHA256_AMD64=c72477ae6c3a8e7d817a322f43da70e4643e75ee5c21265f1c19c894273b7428
ARG MISE_SHA256_ARM64=6ee0bd8173f1347514f4974d55fb1fae13aa7f6de0a55338adbefa0667cad7e5

RUN set -eu; \
    case "$TARGETARCH" in \
      amd64) h=x86_64 hs=$HERDR_SHA256_AMD64 m=x64 ms=$MISE_SHA256_AMD64 ;; \
      arm64) h=aarch64 hs=$HERDR_SHA256_ARM64 m=arm64 ms=$MISE_SHA256_ARM64 ;; \
      *) echo "unsupported architecture: $TARGETARCH" >&2; exit 1 ;; \
    esac; \
    curl -fsSL -o /usr/local/bin/herdr \
        "https://github.com/herdrdev/herdr/releases/download/v$HERDR_VERSION/herdr-linux-$h"; \
    echo "$hs  /usr/local/bin/herdr" | sha256sum -c -; \
    curl -fsSL -o /usr/local/bin/mise \
        "https://github.com/jdx/mise/releases/download/v$MISE_VERSION/mise-v$MISE_VERSION-linux-$m"; \
    echo "$ms  /usr/local/bin/mise" | sha256sum -c -; \
    chmod 755 /usr/local/bin/herdr /usr/local/bin/mise

# The mark of this image: the scenarios act on the machine they run on, so they ask for it (tests/e2e/conftest.py).
RUN useradd --create-home --shell /bin/zsh e2e && touch /etc/herdr-kit-e2e-container
USER e2e
WORKDIR /home/e2e
