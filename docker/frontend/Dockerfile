# The console's web server and its HTTPS edge, one image with two commands. For x86-64 and ARM64. Building downloads
# the base image (80 MB) and the packages (124 MB). Built and run on ARM64; not built for x86-64 so far.
#   docker build -f docker/frontend/Dockerfile -t tensorramp-frontend:local .
FROM node:22-bookworm-slim@sha256:c88745c2d38bc82ba20d2bdfdb18423b1d2b8968dbcfc6dbae140044ed14b31e
WORKDIR /app
ENV NEXT_TELEMETRY_DISABLED=1
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --ignore-scripts --no-audit --no-fund && echo "downloaded $(du -sm /root/.npm | cut -f1) MB of packages" && rm -rf /root/.npm
COPY frontend/ ./
# The landing page reads it from here, as in the repository.
COPY backend/tensorramp/evidence_catalogue.json /backend/tensorramp/
RUN node_modules/.bin/next build && rm -rf .next/cache && mkdir .next/cache
# The package managers are not needed any more, and scanners report faults in what they bring along.
RUN rm -rf /usr/local/lib/node_modules /opt/yarn-* /usr/local/bin/npm /usr/local/bin/npx /usr/local/bin/corepack /usr/local/bin/yarn /usr/local/bin/yarnpkg
ENV NODE_ENV=production
USER 65532:65532
CMD ["node", "node_modules/next/dist/bin/next", "start", "--hostname", "127.0.0.1", "--port", "3100"]
