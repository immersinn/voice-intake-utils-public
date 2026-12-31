# SPDX-License-Identifier: AGPL-3.0-or-later
# Build context: repository root.
FROM node:26-alpine AS build
WORKDIR /ui
COPY ui/package*.json ./
RUN npm ci
# Copy sources explicitly so a local node_modules/dist never enters the image.
COPY ui/index.html ui/vite.config.ts ui/tsconfig*.json ui/eslint.config.js ./
COPY ui/public ./public
COPY ui/src ./src
RUN npm run build

FROM caddy:2-alpine
# Caddy only needs root to bind privileged ports; we listen on :8080, so run as a
# dedicated user. /data and /config are Caddy's writable state directories.
RUN addgroup -S caddy && adduser -S -G caddy -H caddy \
    && mkdir -p /data /config && chown -R caddy:caddy /data /config
COPY deploy/Caddyfile /etc/caddy/Caddyfile
COPY --from=build /ui/dist /srv
# The image ships the project, so it carries the licence and the third-party notices (task 10.7).
COPY LICENSE NOTICE /usr/share/doc/voiceintake/
# OS_REFRESH (round 5 F5): the Alpine security upgrade as its own last root layer, so a new value re-runs only it;
# `make images` and CI pass a new value per build, the stacks one per day.
ARG OS_REFRESH=none
RUN echo "os refresh ${OS_REFRESH}" && apk upgrade --no-cache
USER caddy
EXPOSE 8080
