# syntax=docker/dockerfile:1.4
# LibreOffice + unoserver sidecar for joex Office conversion.
# The XML-RPC port has no authentication, so this service is attached only to
# the internal "office" network shared with the joex worker.
FROM ubuntu:24.04

ARG HTTP_PROXY
ARG HTTPS_PROXY
ARG NO_PROXY
ARG http_proxy
ARG https_proxy
ARG no_proxy

ENV DEBIAN_FRONTEND=noninteractive \
    LANG=C.UTF-8 \
    TZ=UTC \
    HOME=/tmp

# Respect the optional build proxy; keep Ubuntu's native signature checks.
RUN sed -i 's|http://archive.ubuntu.com/ubuntu/|http://mirrors.ustc.edu.cn/ubuntu/|g; s|http://security.ubuntu.com/ubuntu/|http://mirrors.ustc.edu.cn/ubuntu/|g' /etc/apt/sources.list.d/ubuntu.sources \
    && apt-get update \
    && apt-get install -y --no-install-recommends \
      ca-certificates \
      fonts-dejavu \
      fonts-droid-fallback \
      fonts-freefont-ttf \
      fonts-noto-core \
      libreoffice-calc-nogui \
      libreoffice-core-nogui \
      libreoffice-impress-nogui \
      libreoffice-writer-nogui \
      python3 \
      python3-uno \
      python3-venv \
      tzdata \
    && rm -rf /var/lib/apt/lists/*

# --system-site-packages exposes the distro python3-uno bridge to the daemon.
RUN python3 -m venv --system-site-packages /opt/unoserver \
    && /opt/unoserver/bin/pip install --no-cache-dir "unoserver==3.7"

RUN mkdir -p /tmp \
    && chmod 1777 /tmp

USER 65534:65534

EXPOSE 2003

ENTRYPOINT ["/opt/unoserver/bin/unoserver"]
CMD ["--interface", "0.0.0.0", "--port", "2003", "--uno-interface", "127.0.0.1", "--uno-port", "2002", "--conversion-timeout", "120"]
