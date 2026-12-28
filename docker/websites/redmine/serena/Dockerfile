# syntax=docker/dockerfile:1
#
# Redmine symbol-analysis image.
#
# The website runs Ruby 4.0.6, but Redmine declares Ruby >= 3.2.0, so the
# analysis image uses its own Ruby runtime (Ubuntu 24.04 ships 3.2) and a
# separately installed ruby-lsp instead of loading the application Gemfile.
# Ruby is the only language analysed: Redmine's business logic is Ruby, while
# vendor/javascript and app/assets/javascripts are committed front-end assets.
FROM ubuntu:24.04

RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates curl git python3.12 python3.12-venv ruby ruby-dev build-essential \
    && rm -rf /var/lib/apt/lists/*

RUN python3.12 -m venv /opt/serena \
    && /opt/serena/bin/pip install --no-cache-dir 'serena-agent==1.7.0'

# ruby-lsp runs from an isolated GEM_HOME; the shared wrapper sets
# BUNDLE_GEMFILE=/dev/null so the application bundle is never loaded.
RUN GEM_HOME=/opt/ruby-lsp GEM_PATH=/opt/ruby-lsp gem install ruby-lsp -v 0.26.8 --no-document
COPY --from=serena-tools /ruby-lsp /usr/local/bin/ruby-lsp
COPY serena/serena_config.yml /root/.serena/serena_config.yml
RUN chmod +x /usr/local/bin/ruby-lsp

WORKDIR /source
COPY --from=serena-tools /probe.py /opt/wcs/probe-serena.py
# Serena stores project configuration and the index under
# /var/lib/wcs/serena, never inside the read-only source mount.
COPY serena/project.yml /var/lib/wcs/serena/project.yml

# Online warm-up: let ruby-lsp install/download its dependencies, index the
# source and persist its caches, then query a real Redmine symbol.
RUN --mount=type=bind,source=src,target=/source \
    /opt/serena/bin/python /opt/wcs/probe-serena.py /source app/models/user.rb User/salt_password
# Offline restart: the same query must succeed with the network disabled.
RUN --network=none --mount=type=bind,source=src,target=/source \
    /opt/serena/bin/python /opt/wcs/probe-serena.py /source app/models/user.rb User/salt_password

EXPOSE 9121
CMD ["/opt/serena/bin/serena", "start-mcp-server", "--transport", "streamable-http", "--host", "0.0.0.0", "--port", "9121", "--project", "/source", "--context", "ide"]
