# syntax=docker/dockerfile:1
FROM ubuntu:24.04@sha256:68ee22004a9109b44973313b02ff7b1de250f1de0f5ecb628d73f579aaff33ac

RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates curl tigervnc-standalone-server openbox websockify \
    x11-utils fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*

ARG NOVNC_VERSION=1.7.0
RUN mkdir -p /opt/noVNC \
    && curl -fsSL "https://github.com/novnc/noVNC/archive/refs/tags/v${NOVNC_VERSION}.tar.gz" \
    | tar -xz -C /opt/noVNC --strip-components=1 \
    && printf '%s\n' "$NOVNC_VERSION" > /opt/noVNC/VERSION

COPY --chmod=755 entrypoint.sh /usr/local/bin/wcs-vnc
LABEL org.opencontainers.image.title="WCS shared display" \
    org.opencontainers.image.version="0.1.0"
ENTRYPOINT ["/usr/local/bin/wcs-vnc"]
CMD ["-geometry", "1920x1080", "-depth", "24"]
