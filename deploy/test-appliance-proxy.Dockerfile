ARG PROXY_IMAGE
FROM ${PROXY_IMAGE}
# Disposable external HTTPS proxy, never part of the product or release images.
COPY ci/appliance-nginx.conf /etc/nginx/nginx.conf
USER 101:101
