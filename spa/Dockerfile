# Development stage
FROM docker.io/library/node:20-alpine AS development

WORKDIR /app

# Copy package files
COPY package*.json ./

# Install all dependencies (including devDependencies for Vite)
RUN npm ci

# Copy configuration files
COPY vite.config.ts ./
COPY tailwind.config.js ./
COPY components.json ./
COPY tsconfig.json ./
COPY tsconfig.node.json ./
COPY index.html ./

# Copy source code
COPY src/ ./src/

# Copy and set up the entrypoint script
COPY docker-entrypoint.sh /app/docker-entrypoint.sh
RUN chmod +x /app/docker-entrypoint.sh

# Reads a Zitadel-generated env file at start (docker/with-generated-env.sh),
# from the "wrapper" build context: ./docker, which is outside this one.
COPY --from=wrapper with-generated-env.sh /stuf/with-generated-env.sh

# Use entrypoint with "dev" argument
ENTRYPOINT ["/app/docker-entrypoint.sh", "dev"]

# Build stage (intermediate — not published)
FROM docker.io/library/node:20-alpine AS build

WORKDIR /app

COPY package*.json ./
RUN npm ci

COPY vite.config.ts ./
COPY tailwind.config.js ./
COPY components.json ./
COPY tsconfig.json ./
COPY tsconfig.node.json ./
COPY index.html ./
COPY src/ ./src/
COPY public/ ./public/

RUN npm run build

# Deploy stage — nginx serving the built assets. Pinned to a release with
# the fixes for CVE-2026-123007 and CVE-2026-123633 (1.31.9) and for
# CVE-2026-132779 (1.31.10), so a cached older image can't be reused.
FROM docker.io/library/nginx:1.31.10-alpine AS production

COPY --from=build /app/build /usr/share/nginx/html
COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY nginx-entrypoint.sh /docker-entrypoint.d/10-runtime-config.sh
RUN chmod +x /docker-entrypoint.d/10-runtime-config.sh

# As in the development stage, from the "wrapper" build context.
COPY --from=wrapper with-generated-env.sh /stuf/with-generated-env.sh

EXPOSE 80

HEALTHCHECK --interval=30s --timeout=10s --start-period=5s --retries=3 \
    CMD curl -f http://localhost || exit 1
