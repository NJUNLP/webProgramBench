# syntax=docker/dockerfile:1
# One Homeland image serves three roles:
#   target -> Nginx :80, the only browser entry point; serves /assets, /packs,
#             /system and /uploads, and generates CarrierWave thumbnails with
#             the native image_filter module.
#   app    -> Puma :7000; runs migrations, the idempotent initializer, web
#             requests and the export bundle.
#   worker -> Sidekiq; consumes the mailers/notifications/cleanup queues and
#             loads the sidekiq-cron schedule.
# The upstream homeland/base:3.3-alpine base image is private, so both stages
# start from the public ruby:3.3-alpine image instead.

FROM ruby:3.3-alpine AS build
ARG HTTP_PROXY
ARG HTTPS_PROXY
ARG NO_PROXY
ARG http_proxy
ARG https_proxy
ARG no_proxy

ENV RAILS_ENV=production \
    RACK_ENV=production \
    LANG=C.UTF-8 \
    BUNDLE_JOBS=4 \
    BUNDLE_RETRY=3

# Native extension toolchain plus Node/Yarn for shakapacker assets.
# libpq-dev, libxml2-dev, libxslt-dev and yaml-dev cover pg, nokogiri and psych;
# build-base/cmake/clang cover sassc and jieba-rb on musl.
RUN apk add --no-cache \
      build-base \
      ca-certificates \
      clang \
      clang-dev \
      cmake \
      git \
      libffi-dev \
      libpq-dev \
      libxml2-dev \
      libxslt-dev \
      linux-headers \
      nodejs \
      npm \
      openssl-dev \
      pkgconf \
      python3 \
      tzdata \
      yaml-dev \
      yarn \
      zlib-dev

WORKDIR /home/app/homeland

COPY src/Gemfile src/Gemfile.lock ./
RUN gem install bundler -v 2.5.3 --no-document \
 && bundle config set --local without 'development test' \
 && bundle install \
 && rm -rf /usr/local/bundle/cache

COPY src/package.json src/yarn.lock ./
RUN yarn install --frozen-lockfile --network-timeout 600000

COPY src/ ./
RUN mkdir -p tmp/pids tmp/cache log public/uploads storage \
 && SECRET_KEY_BASE=build-only-secret-key-base-not-used-at-runtime-0000 \
      RAILS_PRECOMPILE=1 \
      bundle exec rails assets:precompile \
 && rm -rf app/javascript test

FROM ruby:3.3-alpine AS target
ARG HTTP_PROXY
ARG HTTPS_PROXY
ARG NO_PROXY
ARG http_proxy
ARG https_proxy
ARG no_proxy

ENV RAILS_ENV=production \
    RACK_ENV=production \
    RAILS_SERVE_STATIC_FILES=true \
    RAILS_LOG_TO_STDOUT=true \
    RUBY_YJIT_ENABLE=true \
    LANG=C.UTF-8

# curl is required by the container health checks. nginx plus the image_filter
# module preserve upstream's on-the-fly !large/!lg/!md/!sm/!xs thumbnails.
RUN apk add --no-cache \
      ca-certificates \
      curl \
      imagemagick \
      libstdc++ \
      libxml2 \
      libxslt \
      nginx \
      nginx-mod-http-image-filter \
      postgresql-client \
      tzdata \
 && rm -f /etc/nginx/conf.d/default.conf

WORKDIR /home/app/homeland

COPY --from=build /usr/local/bundle /usr/local/bundle
COPY --from=build /home/app/homeland /home/app/homeland
COPY src/config/nginx/ /etc/nginx/
COPY scripts/ /opt/wcs/
COPY input/ /opt/wcs/input/
COPY --from=endpoint-tools / /opt/wcs/endpoint-tools/

RUN chmod +x /etc/nginx/start /etc/nginx/build \
 && chmod +x /opt/wcs/*.sh /opt/wcs/export-schema \
 && mkdir -p /exports /home/app/log /home/app/pids /home/app/cache \
      /home/app/homeland/tmp/pids /home/app/homeland/log \
      /home/app/homeland/public/uploads /home/app/homeland/storage \
 && rm -f /etc/nginx/conf.d/default.conf

EXPOSE 80 7000
