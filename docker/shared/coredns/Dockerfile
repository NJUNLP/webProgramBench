# syntax=docker/dockerfile:1
FROM busybox:1.36.1-musl AS tools
FROM coredns/coredns:1.15.0

# Keep the official DNS implementation; BusyBox only supplies the readiness probe.
COPY --from=tools /bin/busybox /bin/busybox
COPY Corefile /etc/coredns/Corefile
LABEL org.opencontainers.image.title="WCS experiment DNS" \
    org.opencontainers.image.version="0.1.0"
CMD ["-conf", "/etc/coredns/Corefile"]
