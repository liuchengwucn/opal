# OPAL harness image: the agent sandbox and the gate containers both run from it.
#
# Build (linux/amd64 and linux/arm64):
#   docker build -t opal-harness:dev docker/
# Behind a proxy, pass the standard build arguments, e.g.
#   docker build --build-arg HTTPS_PROXY=http://proxy.example:3128 \
#                --build-arg HTTP_PROXY=http://proxy.example:3128 -t opal-harness:dev docker/
# (proxy build arguments are not persisted in the image layers).
#
# The image contains no OPAL code: the harness mounts src/, lean/ and configs/ of
# the opal checkout read-only at /opt/opal and runs `python3 -m opal...` with
# PYTHONPATH=/opt/opal/src. Only the Python standard library is needed for the
# gate; the reference agent driver additionally needs claude-agent-sdk and anyio.
FROM debian:bookworm-slim
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
        ca-certificates curl git python3 python3-pip nodejs npm ripgrep \
    && rm -rf /var/lib/apt/lists/*

# Claude Code CLI, the runtime behind the Claude Agent SDK (Node 18 from bookworm
# satisfies its requirement). Versions are pinned to the ones used in the paper.
RUN npm install -g @anthropic-ai/claude-code@2.1.211
RUN pip3 install --no-cache-dir --break-system-packages --retries 5 --timeout 120 \
        "claude-agent-sdk==0.2.120" "anyio>=4"

# elan, without any toolchain. Lean toolchains are not baked into the image:
# benchmark instances span more than a dozen toolchains, and the harness mounts a
# persistent host directory ([sandbox] elan_root, default ~/.cache/opal/elan) at
# /elan with ELAN_HOME=/elan. The elan proxies in /opt/elan/bin honor ELAN_HOME,
# so `lake`/`lean` resolve the toolchain named by the project's lean-toolchain file
# and download it into /elan/toolchains on first use (this needs network access
# from the container); later containers reuse it.
# PATH lists /elan/bin first so that a mounted store that carries its own elan
# installation (e.g. an existing Linux ~/.elan) uses its own proxies; a fresh
# store has no bin/ directory and the image's /opt/elan/bin proxies are used.
# /opt/elan is world-readable but not writable: containers run with the host uid
# (not root), so without the /elan mount no toolchain can be installed.
# The installer is saved to disk before it runs: `curl | sh` would "succeed" with
# an empty script when the download fails and produce an image without elan.
ENV ELAN_HOME=/opt/elan
RUN curl -sSf --retry 3 -o /tmp/elan-init.sh https://elan.lean-lang.org/elan-init.sh \
    && sh /tmp/elan-init.sh -y --no-modify-path --default-toolchain none \
    && rm /tmp/elan-init.sh \
    && chmod -R a+rX /opt/elan \
    && /opt/elan/bin/elan --version
ENV PATH="/elan/bin:/opt/elan/bin:/usr/local/bin:${PATH}"

# The container is the sandbox. IS_SANDBOX=1 lets Claude Code accept
# bypassPermissions when the container runs as root (otherwise the CLI refuses to
# start with "--dangerously-skip-permissions cannot be used with root"). The harness
# itself runs containers with the host uid; the variable only matters for root runs.
ENV IS_SANDBOX=1
