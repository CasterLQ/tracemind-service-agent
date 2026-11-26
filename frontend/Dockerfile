FROM node:24-alpine AS build
WORKDIR /web
COPY package.json package-lock.json ./
RUN npm ci
COPY . .
RUN npm run build

FROM node:24-alpine
WORKDIR /web
COPY --from=build /web/dist ./dist
COPY server.mjs ./server.mjs
ENV WEB_HOST=0.0.0.0 WEB_PORT=5173 WEB_API_UPSTREAM=http://knowledge-api:8000 WEB_QUERY_UPSTREAM=http://query-api:8000
USER node
EXPOSE 5173
CMD ["node", "server.mjs"]
