# The web app. Its address of the API is fixed when it is built.
# node:24-slim, pinned by digest.
FROM node@sha256:57701ab7c5e907b8a28c043c4ae5dad66156fc2016bc05602f07d688cf2c0202
ENV NEXT_TELEMETRY_DISABLED=1 COREPACK_ENABLE_DOWNLOAD_PROMPT=0
ARG API_PORT=8000
ENV API_URL=http://127.0.0.1:$API_PORT
RUN corepack enable
WORKDIR /app
COPY web/package.json web/pnpm-lock.yaml web/pnpm-workspace.yaml ./
RUN pnpm install --frozen-lockfile
COPY web/ ./
RUN pnpm build
USER node
CMD ["sh", "-c", "exec node_modules/.bin/next start -H 127.0.0.1 -p $WEB_PORT"]
