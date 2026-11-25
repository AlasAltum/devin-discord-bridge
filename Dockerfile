FROM python:3.13-slim-bookworm

RUN apt-get update \
    && apt-get install -y --no-install-recommends git openssh-client curl ca-certificates jq ripgrep procps \
    && rm -rf /var/lib/apt/lists/* \
    && useradd -m -u 1000 bridge

# Devin CLI is installed outside the runtime HOME (/data/home lives on a mounted volume).
# The installer ends with an interactive `devin setup` that fails without a login
# ("Login canceled"), so stdin is closed and a non-zero exit is tolerated only when
# the binary exists and runs.
RUN curl -fsSL -o /tmp/install-devin.sh https://cli.devin.ai/install.sh \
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

COPY docker/entrypoint.sh /usr/local/bin/entrypoint.sh
USER 1000:1000
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["python", "-m", "bridge"]
