FROM node:22-bookworm-slim
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends bash util-linux chromium xvfb x11-utils fluxbox x11vnc novnc websockify ca-certificates && rm -rf /var/lib/apt/lists/* && useradd --system --create-home writer
COPY services/writer/package.json services/writer/package-lock.json ./
RUN npm ci --omit=dev --ignore-scripts
COPY services/writer/src ./src
COPY services/writer/vendor ./vendor
COPY services/writer/entrypoint.sh services/writer/browser-entrypoint.sh ./
RUN chmod +x ./entrypoint.sh ./browser-entrypoint.sh && mkdir -p /browser-profile && chmod 700 /browser-profile && chown -R writer:writer /app /browser-profile
USER writer
EXPOSE 3100 6080
ENTRYPOINT ["./entrypoint.sh"]
