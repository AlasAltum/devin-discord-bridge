FROM python:3.13-slim-bookworm@sha256:e7eb637a371cde6969075753238611dfda78dc9eeea4b5790708ebf4f1addee7

RUN apt-get update \
    && apt-get install -y --no-install-recommends git openssh-client curl ca-certificates jq ripgrep procps \
    && rm -rf /var/lib/apt/lists/* \
    && useradd -m -u 1000 bridge

# Tool versions are pinned and third-party downloads are checked with sha256sum before use.
# INSTALL_MCP_RUNTIMES=false builds a slim image without Node.js, pnpm and uv (gh stays).
ARG INSTALL_MCP_RUNTIMES=true
ARG NODE_VERSION=26.13.1
ARG PNPM_VERSION=12.23.0
ARG PNPM_SHA256=dd03f7616625ff8f13d952f641f0864a2300d73d0a751a682737615bd9f9a7a2
ARG UV_VERSION=0.13.10
ARG GH_VERSION=2.106.0
ARG DEVIN_VERSION=3000.17.20
ARG DEVIN_SETUP_SHA256=7a6bb57383e27c13943b7c35bb5885dae0a8a335b1c5c88e63c94f27a7a1e25e
RUN set -eu; \
    cd /tmp; \
    base="https://github.com/cli/cli/releases/download/v${GH_VERSION}"; \
    curl -fsSL --retry 3 -O "$base/gh_${GH_VERSION}_linux_arm64.tar.gz"; \
    curl -fsSL --retry 3 -O "$base/gh_${GH_VERSION}_checksums.txt"; \
    grep " gh_${GH_VERSION}_linux_arm64.tar.gz\$" "gh_${GH_VERSION}_checksums.txt" | sha256sum -c -; \
    tar -xzf "gh_${GH_VERSION}_linux_arm64.tar.gz"; \
    install -m 0755 "gh_${GH_VERSION}_linux_arm64/bin/gh" /usr/local/bin/gh; \
    rm -rf /tmp/gh_*; \
    gh --version
# npm and npx stay installed on purpose (vendor MCP docs use `npx -y ...`); pnpm is the documented default.
RUN set -eu; \
    if [ "$INSTALL_MCP_RUNTIMES" = "true" ]; then \
      apt-get update; \
      apt-get install -y --no-install-recommends libatomic1; \
      rm -rf /var/lib/apt/lists/*; \
      cd /tmp; \
      node_base="https://nodejs.org/dist/v${NODE_VERSION}"; \
      node_tgz="node-v${NODE_VERSION}-linux-arm64.tar.gz"; \
      curl -fsSL --retry 3 -O "$node_base/$node_tgz"; \
      curl -fsSL --retry 3 -O "$node_base/SHASUMS256.txt"; \
      grep " $node_tgz\$" SHASUMS256.txt | sha256sum -c -; \
      tar -xzf "$node_tgz" -C /usr/local --strip-components=1 --exclude=CHANGELOG.md --exclude=LICENSE --exclude=README.md; \
      curl -fsSL --retry 3 -o pnpm.tar.gz "https://github.com/pnpm/pnpm/releases/download/v${PNPM_VERSION}/pnpm-linux-arm64.tar.gz"; \
      echo "${PNPM_SHA256}  pnpm.tar.gz" | sha256sum -c -; \
      mkdir -p /opt/pnpm; \
      tar -xzf pnpm.tar.gz -C /opt/pnpm; \
      chmod -R a+rX /opt/pnpm; \
      ln -s /opt/pnpm/pnpm /usr/local/bin/pnpm; \
      uv_tgz="uv-aarch64-unknown-linux-gnu.tar.gz"; \
      uv_base="https://github.com/astral-sh/uv/releases/download/${UV_VERSION}"; \
      curl -fsSL --retry 3 -O "$uv_base/$uv_tgz"; \
      curl -fsSL --retry 3 -O "$uv_base/$uv_tgz.sha256"; \
      sha256sum -c "$uv_tgz.sha256"; \
      tar -xzf "$uv_tgz"; \
      install -m 0755 uv-aarch64-unknown-linux-gnu/uv uv-aarch64-unknown-linux-gnu/uvx /usr/local/bin/; \
      rm -rf /tmp/node-v* /tmp/SHASUMS256.txt /tmp/pnpm.tar.gz /tmp/uv-*; \
      node --version && pnpm --version && uv --version && uvx --version; \
    fi
# Global pnpm bins and `uv tool` bins live on the persistent HOME.
ENV PNPM_HOME=/data/home/.local/share/pnpm
ENV PATH="/data/home/.local/share/pnpm:/data/home/.local/bin:${PATH}"
# Devin CLI is installed outside the runtime HOME (/data/home lives on a mounted volume).
# The installer ends with an interactive `devin setup` that fails without a login
# ("Login canceled"), so stdin is closed and a non-zero exit is tolerated only when
# the binary exists and runs.
RUN curl -fsSL --retry 3 -o /tmp/install-devin.sh "https://static.devin.ai/cli/${DEVIN_VERSION}/setup.sh" \
    && echo "${DEVIN_SETUP_SHA256}  /tmp/install-devin.sh" | sha256sum -c - \
    && (HOME=/opt/devin-home bash /tmp/install-devin.sh </dev/null || echo "installer exited non-zero (devin setup needs a login); checking the binary") \
    && rm /tmp/install-devin.sh \
    && chmod -R a+rX /opt/devin-home \
    && test -x /opt/devin-home/.local/share/devin/cli/_versions/current/bin/devin \
    && ln -s /opt/devin-home/.local/share/devin/cli/_versions/current/bin/devin /usr/local/bin/devin
RUN devin version

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY bridge/ bridge/

RUN mkdir -p /data/home && chown -R 1000:1000 /data
ENV DATA_DIR=/data HOME=/data/home PYTHONUNBUFFERED=1

COPY docker/devin-agents.md /usr/local/share/devin-bridge/AGENTS.md
COPY docker/entrypoint.sh /usr/local/bin/entrypoint.sh
USER 1000:1000
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["python", "-m", "bridge"]
