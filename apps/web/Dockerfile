FROM node:22-alpine AS builder

WORKDIR /app
ENV CI=true COREPACK_ENABLE_DOWNLOAD_PROMPT=0

RUN corepack enable && corepack prepare pnpm@11.25.0 --activate

COPY apps/web/package.json apps/web/pnpm-lock.yaml ./
RUN pnpm install --frozen-lockfile --config.minimum-release-age=0 --dangerously-allow-all-builds

COPY apps/web/ ./
RUN pnpm build

FROM nginxinc/nginx-unprivileged:1.27-alpine

COPY infra/nginx/default.conf /etc/nginx/conf.d/default.conf
COPY --from=builder /app/dist /usr/share/nginx/html

EXPOSE 8080
