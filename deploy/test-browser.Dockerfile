FROM node:20.20.2-bookworm-slim
ENV PLAYWRIGHT_BROWSERS_PATH=/opt/browser-resources
WORKDIR /tests
COPY frontend/package.json frontend/package-lock.json ./
RUN test "$(node --version)" = v20.20.2 && test "$(npm --version)" = 10.8.2 \
    && npm ci --ignore-scripts \
    && ./node_modules/.bin/playwright install --with-deps --only-shell chromium \
    && apt-get install -y --no-install-recommends ca-certificates libnss3-tools \
    && rm -rf /var/lib/apt/lists/* /root/.npm
COPY frontend/playwright.config.ts ./
COPY frontend/e2e ./e2e
ENV HOME=/home/node NODE_EXTRA_CA_CERTS=/ca/browser-job.crt
USER 1000:1000
CMD ["sh", "-c", "mkdir -p $HOME/.pki/nssdb && certutil -N --empty-password -d sql:$HOME/.pki/nssdb && certutil -A -d sql:$HOME/.pki/nssdb -n browser-job -t C,, -i /ca/browser-job.crt && npm run test:browser"]
