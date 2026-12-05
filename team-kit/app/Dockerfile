FROM node:20-alpine AS build
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY public ./public
COPY src ./src
ARG MOTIV_READ_ONLY=0
ENV REACT_APP_STAND_URL=/api REACT_APP_AGENT_URL=/api/chat REACT_APP_MOTIV_DEMO=1 REACT_APP_MOTIV_READ_ONLY=${MOTIV_READ_ONLY}
RUN npm run build

FROM nginx:1.27-alpine
COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /app/build /usr/share/nginx/html
EXPOSE 80
