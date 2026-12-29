FROM node:22.23.5-bookworm-slim AS bundle

WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY tsconfig.json ./
COPY public ./public
COPY src ./src
RUN node -e "import('@remotion/bundler').then((m) => m.bundle({ entryPoint: 'src/index.ts', publicDir: 'public', outDir: '/app/build', enableCaching: false }))"

FROM node:22.23.5-bookworm-slim

# libraries Chrome Headless Shell needs to draw the frames, and sans, serif and mono fonts for the model's animations
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
       libnss3 libdbus-1-3 libatk1.0-0 libgbm1 libasound2 libxrandr2 libxkbcommon0 libxfixes3 \
       libxcomposite1 libxdamage1 libatk-bridge2.0-0 libpango-1.0-0 libcairo2 libcups2 fonts-liberation \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
RUN chown node:node /app
USER node
COPY --chown=node:node package.json package-lock.json ./
RUN npm ci --omit=dev --no-audit --no-fund && npm cache clean --force
RUN node -e "import('@remotion/renderer').then((m) => m.ensureBrowser())"
COPY --chown=node:node --from=bundle /app/build ./build
COPY --chown=node:node server.mjs ./

CMD ["node", "server.mjs"]
