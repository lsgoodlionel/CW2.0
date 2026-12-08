# ---- 构建阶段 ----
FROM node:24-alpine AS build
WORKDIR /app
COPY package.json package-lock.json* ./
RUN npm install
COPY . .
ARG BUILD_COMMIT=""
ENV CW_BUILD_COMMIT=${BUILD_COMMIT}
RUN npm run build

# ---- 运行阶段:Nginx 托管静态文件 + 反代 /api ----
FROM nginx:1.27-alpine
COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /app/dist /usr/share/nginx/html
EXPOSE 80
CMD ["nginx", "-g", "daemon off;"]
