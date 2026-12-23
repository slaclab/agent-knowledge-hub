FROM node:24.24.0-alpine@sha256:deb5d6677935319519001805859a80efb24b45a7e9e291f574809f3b938eba6f AS builder

WORKDIR /app

COPY package.json package-lock.json ./
RUN npm ci

COPY . .
RUN npm run build

FROM node:24.24.0-alpine@sha256:deb5d6677935319519001805859a80efb24b45a7e9e291f574809f3b938eba6f AS runner

WORKDIR /app

ENV NODE_ENV=production

COPY --from=builder /app/.next/standalone ./
COPY --from=builder /app/.next/static ./.next/static

# Run as the image's unprivileged node user, UID 1000 (#033). The app files stay owned by root,
# so the server cannot change its own code. Next.js writes only its cache, which the cluster
# mounts as an emptyDir.
RUN mkdir -p .next/cache && chown 1000:1000 .next/cache
USER 1000:1000

EXPOSE 3000

CMD ["node", "--max-http-header-size=65536", "server.js"]
