# Frontend image: build the bundle, then serve it as static files.
#
# The runtime stage is nginx with no Node in it. A React app compiles to
# static assets; shipping the toolchain that produced them would multiply the
# image size and the patch surface for nothing.

# ---- build ---------------------------------------------------------------- #
FROM node:20-alpine AS build

WORKDIR /app

# Dependencies in their own layer, keyed on the lockfile.
COPY package.json package-lock.json ./
RUN npm ci

COPY . .

# VITE_* values are compiled into the bundle, so they are build arguments
# rather than runtime environment. Never pass an API key here: anything in the
# bundle is readable by anyone who loads the page. The operator key is typed
# into the sign-in screen at runtime and kept in sessionStorage.
ARG VITE_API_URL=/
ENV VITE_API_URL=$VITE_API_URL

RUN npm run build

# ---- runtime -------------------------------------------------------------- #
FROM nginx:1.27-alpine AS runtime

COPY --from=build /app/dist /usr/share/nginx/html
COPY nginx.conf /etc/nginx/conf.d/default.conf

EXPOSE 80

# 127.0.0.1, not localhost. In this image /etc/hosts maps localhost to ::1 as
# well as 127.0.0.1, wget tries the IPv6 address first, and nginx is listening
# on `listen 80` which is IPv4 only -- so the check failed 182 times in a row
# while the site served every request perfectly. An unhealthy container that
# is actually fine is worse than no healthcheck: it is the signal an
# orchestrator restarts on.
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD wget -qO- http://127.0.0.1/ >/dev/null 2>&1 || exit 1
