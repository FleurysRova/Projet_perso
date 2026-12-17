# Build context: repository root.
# Stage 1 builds the React SPA, stage 2 serves it with nginx and proxies /api and /ws.

FROM node:22-alpine AS frontend
WORKDIR /src
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

FROM nginx:1.27-alpine
RUN rm -f /etc/nginx/conf.d/default.conf
COPY infra/nginx/nginx.conf /etc/nginx/nginx.conf
COPY infra/nginx/snippets/ /etc/nginx/snippets/
COPY infra/nginx/http.conf /etc/nginx/conf.d/default.conf
COPY --from=frontend /src/dist /usr/share/nginx/html
