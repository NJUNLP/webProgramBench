# syntax=docker/dockerfile:1
# Analysis runtime is independent of the application runtime: the website runs
# on ruby:3.3-alpine, while this image uses Ubuntu 24.04's system Ruby 3.2 plus
# an isolated ruby-lsp bundle. The site's Gemfile is never loaded.
FROM ubuntu:24.04

# The build host reaches the Ubuntu archive through an HTTP proxy that
# intermittently answers 502 on the ~100 MB Ruby/Python package set. Keep apt's
# package cache and lists in BuildKit cache mounts and retry the install in a
# loop: every attempt keeps the archives it already downloaded and only
# refetches what the proxy failed to deliver.
RUN --mount=type=cache,target=/var/cache/apt,sharing=locked \
    --mount=type=cache,target=/var/lib/apt/lists,sharing=locked \
    bash -c 'set -eu; \
      apt-get -o Acquire::Retries=10 -o Acquire::http::Timeout=60 -o Acquire::http::Pipeline-Depth=0 update; \
      for attempt in 1 2 3 4 5 6 7 8; do \
        if apt-get -o Acquire::Retries=10 -o Acquire::http::Timeout=60 -o Acquire::http::Pipeline-Depth=0 \
             install -y --no-install-recommends \
             ca-certificates curl git python3.12 python3.12-venv ruby ruby-dev build-essential; then \
          exit 0; \
        fi; \
        echo "apt install attempt ${attempt} failed; retrying with cached archives" >&2; \
      done; \
      exit 1'

RUN --mount=type=cache,target=/root/.cache/pip \
    python3.12 -m venv /opt/serena \
    && /opt/serena/bin/pip install --retries 10 --timeout 60 'serena-agent==1.7.0'

# ruby-lsp lives in its own GEM_HOME; the shared wrapper runs it with
# BUNDLE_GEMFILE=/dev/null so Homeland's bundle is not resolved.
RUN GEM_HOME=/opt/ruby-lsp GEM_PATH=/opt/ruby-lsp gem install ruby-lsp -v 0.26.8 --no-document
COPY --from=serena-tools /ruby-lsp /usr/local/bin/ruby-lsp
COPY serena/serena_config.yml /root/.serena/serena_config.yml
RUN chmod +x /usr/local/bin/ruby-lsp

WORKDIR /source

# Serena configuration and all caches stay outside /source.
COPY --from=serena-tools /probe.py /opt/wcs/probe-serena.py
COPY serena/project.yml /var/lib/wcs/serena/project.yml

# Warm the real Ruby LSP index over the source snapshot while the network is
# available, then prove the same symbol resolves from the saved cache offline.
# User#fullname is a real instance method in app/models/user.rb.
RUN --mount=type=bind,source=src,target=/source \
    /opt/serena/bin/python /opt/wcs/probe-serena.py /source app/models/user.rb User/fullname
RUN --network=none --mount=type=bind,source=src,target=/source \
    /opt/serena/bin/python /opt/wcs/probe-serena.py /source app/models/user.rb User/fullname

EXPOSE 9121
CMD ["/opt/serena/bin/serena", "start-mcp-server", "--transport", "streamable-http", "--host", "0.0.0.0", "--port", "9121", "--project", "/source", "--context", "ide"]
