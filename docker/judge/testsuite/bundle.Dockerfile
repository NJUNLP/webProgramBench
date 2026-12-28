ARG JUDGE_IMAGE=wcs/judge:0.1.0
FROM ${JUDGE_IMAGE}

COPY --from=packages / /opt/wcs/judge-bundle/
USER root
RUN chmod -R a+rX /opt/wcs/judge-bundle
USER ubuntu:ubuntu

ARG WCS_JUDGE_PUBLICATIONS
LABEL io.webclonesuite.judge-bundle.publications="${WCS_JUDGE_PUBLICATIONS}"
