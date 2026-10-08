FROM nginx:1.28.3-alpine
COPY ci/browser-nginx.conf /etc/nginx/nginx.conf
USER 101:101
