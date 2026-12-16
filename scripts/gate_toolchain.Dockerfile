# The gate's toolchain on Linux (10-RULES.md section 5; 07-INFRASTRUCTURE.md section 7).
#
# Python at the version in .python-version, uv, Node 24, Chromium from the distribution and
# gitleaks, the pipeline's secret scanner. The browser is part of this image, so no run of
# the gate downloads one. Base images are referenced by digest. The pipeline builds this
# image once, from base images and package sources the customer allows, where the agent's
# own image does not carry the toolchain. It holds no repository content: the checkout is
# mounted or copied in at run time.
ARG PYTHON_IMAGE=python:3.12.13-slim-bookworm@sha256:4766d8b510c428e595d74b9cc5bbb2fae8e26316fffb4adc89908d79aacd58a2
ARG NODE_IMAGE=node:24.22.2-bookworm-slim@sha256:01d566e8d94d8c619591d78652babfccd3c6992a3dffa9ed5ab39e11cf6c70e9
ARG UV_IMAGE=ghcr.io/astral-sh/uv:0.11.16@sha256:440fd6477af86a2f1b38080c539f1672cd22acb1b1a47e321dba5158ab08864d

FROM ${UV_IMAGE} AS uv
FROM ${NODE_IMAGE} AS node

FROM ${PYTHON_IMAGE}
ARG TARGETARCH
ARG GITLEAKS_VERSION=8.30.1
ARG GITLEAKS_SHA256_ARM64=e4a487ee7ccd7d3a7f7ec08657610aa3606637dab924210b3aee62570fb4b080
ARG GITLEAKS_SHA256_AMD64=551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        bsdextrautils ca-certificates chromium curl fonts-liberation git procps \
    && rm -rf /var/lib/apt/lists/*
RUN set -eu; \
    case "$TARGETARCH" in \
        arm64) asset=linux_arm64; sum=$GITLEAKS_SHA256_ARM64 ;; \
        amd64) asset=linux_x64; sum=$GITLEAKS_SHA256_AMD64 ;; \
        *) echo "No gitleaks build is pinned for $TARGETARCH" >&2; exit 1 ;; \
    esac; \
    curl -fsSL -o /tmp/gitleaks.tar.gz \
        "https://github.com/gitleaks/gitleaks/releases/download/v${GITLEAKS_VERSION}/gitleaks_${GITLEAKS_VERSION}_${asset}.tar.gz"; \
    echo "$sum  /tmp/gitleaks.tar.gz" | sha256sum -c -; \
    tar -xzf /tmp/gitleaks.tar.gz -C /usr/local/bin gitleaks; \
    rm /tmp/gitleaks.tar.gz
# Debian's slim image maps sans-serif and system-ui to Liberation Mono. The screens ask for
# system-ui, so name a sans face for both, and check it took.
RUN printf '%s\n' '<?xml version="1.0"?>' '<!DOCTYPE fontconfig SYSTEM "fonts.dtd">' \
        '<fontconfig>' \
        '<alias><family>sans-serif</family><prefer><family>Liberation Sans</family></prefer></alias>' \
        '<alias><family>system-ui</family><prefer><family>Liberation Sans</family></prefer></alias>' \
        '</fontconfig>' >/etc/fonts/local.conf \
    && fc-cache -f >/dev/null \
    && fc-match system-ui | grep -q 'Liberation Sans' \
    && fc-match sans-serif | grep -q 'Liberation Sans'
COPY --from=uv /uv /usr/local/bin/uv
COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
    && ln -s ../lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx \
    && groupadd --gid 10001 gate \
    && useradd --uid 10001 --gid 10001 --create-home --shell /bin/bash gate
ENV STUDIO_BROWSER_EXECUTABLE=/usr/bin/chromium \
    UV_PYTHON_DOWNLOADS=never \
    LANGSMITH_TRACING=false \
    LANGCHAIN_TRACING_V2=false
USER 10001:10001
WORKDIR /work
