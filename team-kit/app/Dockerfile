# Сборка статики. Адреса задаются ARG при сборке (CRA вшивает REACT_APP_*).
FROM node:20-alpine AS build
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY public ./public
COPY src ./src
# Дефолты — локальный демостенд через nginx /api. Прод передаёт свои ARG из compose.
ARG MOTIV_READ_ONLY=0
ARG REACT_APP_STAND_URL=/api
ARG REACT_APP_AGENT_URL=/api/chat
ARG REACT_APP_MOTIV_DEMO=1
ARG REACT_APP_CLIENT_ID=demo
ARG REACT_APP_CLIENT_SECRET=demo
ENV REACT_APP_STAND_URL=$REACT_APP_STAND_URL \
    REACT_APP_AGENT_URL=$REACT_APP_AGENT_URL \
    REACT_APP_MOTIV_DEMO=$REACT_APP_MOTIV_DEMO \
    REACT_APP_CLIENT_ID=$REACT_APP_CLIENT_ID \
    REACT_APP_CLIENT_SECRET=$REACT_APP_CLIENT_SECRET \
    REACT_APP_MOTIV_READ_ONLY=${MOTIV_READ_ONLY}
RUN npm run build

FROM nginx:1.27-alpine
COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /app/build /usr/share/nginx/html
EXPOSE 80
