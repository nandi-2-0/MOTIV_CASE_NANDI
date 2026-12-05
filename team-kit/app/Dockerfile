FROM node:20-alpine AS build
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY public ./public
COPY src ./src
COPY build.mjs ./
ARG REACT_APP_MOTIV_DEMO=1
ARG MOTIV_READ_ONLY=0
ENV REACT_APP_STAND_URL=/api REACT_APP_AGENT_URL=/api/chat REACT_APP_MOTIV_DEMO=${REACT_APP_MOTIV_DEMO} REACT_APP_MOTIV_READ_ONLY=${MOTIV_READ_ONLY}
RUN npm run build

FROM nginx:stable
RUN apt-get update \
    && apt-get upgrade -y --no-install-recommends \
    && rm -rf /var/lib/apt/lists/* \
    && sed -i '/^[[:space:]]*user[[:space:]]/d; s|^[[:space:]]*pid[[:space:]].*|pid /tmp/nginx.pid;|' /etc/nginx/nginx.conf \
    && chown -R nginx:nginx /var/cache/nginx
RUN apt-get purge -y --autoremove \
    nginx-module-acme nginx-module-geoip nginx-module-image-filter nginx-module-njs nginx-module-xslt
COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /app/build /usr/share/nginx/html
USER nginx
EXPOSE 8080
