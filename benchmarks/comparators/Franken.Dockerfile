ARG FRANKEN_BASE
FROM ${FRANKEN_BASE}
RUN install-php-extensions gd mbstring intl pdo_mysql pdo_pgsql pcntl
COPY performance.ini /usr/local/etc/php/conf.d/zzzz-tensekai-bench.ini
WORKDIR /app
ENTRYPOINT []
CMD ["frankenphp","run","--config","/etc/caddy/Caddyfile","--adapter","caddyfile"]
