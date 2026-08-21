# Smart Vanga Reader — frontend image.
#
# Build context is the REPO ROOT, matching the other two images:
#
#     docker build -f apps/web/Dockerfile -t svr-web .
#
# App Platform static sites can only build from git, and using one would
# have meant authorizing DigitalOcean's GitHub App on the repo. Shipping
# the frontend as a container instead keeps every deployable in DOCR and
# removes the GitHub dependency entirely — at the cost of a service
# instance rather than free static hosting.

# ── Build ────────────────────────────────────────────────────────────────
FROM node:20-alpine AS build

WORKDIR /app

# npm ci needs both files and installs devDependencies (typescript, vite),
# which the build genuinely requires — `npm run build` is `tsc -b && vite build`.
COPY apps/web/package.json apps/web/package-lock.json ./
RUN npm ci

COPY apps/web/ ./
# Debug boxes in the reader ("D") are off in deployed builds; pass
# --build-arg VITE_READER_DEBUG=1 to re-enable them for a debug image.
ARG VITE_READER_DEBUG
ENV VITE_READER_DEBUG=$VITE_READER_DEBUG
# api.generated.ts is committed, so no codegen step here — the image must
# not need a running API to build.
RUN npm run build

# ── Serve ────────────────────────────────────────────────────────────────
# nginx-unprivileged runs as a non-root user and listens on 8080, so no
# capability juggling to bind a privileged port.
FROM nginxinc/nginx-unprivileged:1.27-alpine

COPY apps/web/nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /app/dist /usr/share/nginx/html

EXPOSE 8080
