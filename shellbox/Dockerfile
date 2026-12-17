FROM docker.io/library/debian:bookworm-slim

# A disposable agent shellbox: the agent sees only /work, talks only to the
# router, owns nothing else.
RUN apt-get update && apt-get install -y --no-install-recommends \
        bash ca-certificates curl git jq less procps python3 python3-venv ripgrep \
    && rm -rf /var/lib/apt/lists/* \
    && useradd -m -s /bin/bash agent

USER agent
WORKDIR /work
ENV HOME=/home/agent
CMD ["/bin/bash"]
