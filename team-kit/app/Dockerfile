# Сборка статики. Публичные адреса задаются при сборке.
FROM node:20-alpine AS build
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY public ./public
COPY src ./src
COPY build.mjs ./
# Дефолты — локальный демостенд через nginx /api. Прод передаёт свои ARG из compose.
ARG MOTIV_READ_ONLY=0
ARG REACT_APP_STAND_URL=/api
ARG REACT_APP_AGENT_URL=/api/chat
ARG REACT_APP_MOTIV_DEMO=1
ENV REACT_APP_STAND_URL=$REACT_APP_STAND_URL \
    REACT_APP_AGENT_URL=$REACT_APP_AGENT_URL \
    REACT_APP_MOTIV_DEMO=$REACT_APP_MOTIV_DEMO \
    REACT_APP_MOTIV_READ_ONLY=${MOTIV_READ_ONLY}
RUN npm run build

FROM nginx:stable
RUN apt-get update \
    && apt-get upgrade -y --no-install-recommends \
    && rm -rf /var/lib/apt/lists/* \
    && sed -i '/^[[:space:]]*user[[:space:]]/d; s|^[[:space:]]*pid[[:space:]].*|pid /tmp/nginx.pid;|' /etc/nginx/nginx.conf \
    && chown -R nginx:nginx /var/cache/nginx
RUN apt-get purge -y --autoremove \
    curl nginx-module-acme nginx-module-geoip nginx-module-image-filter nginx-module-njs nginx-module-xslt
COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /app/build /usr/share/nginx/html
USER nginx
EXPOSE 8080
