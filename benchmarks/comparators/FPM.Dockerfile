ARG EXTENSION_INSTALLER
ARG FPM_BASE
FROM ${EXTENSION_INSTALLER} AS installer
FROM ${FPM_BASE}
COPY --from=installer /usr/bin/install-php-extensions /usr/local/bin/install-php-extensions
RUN apt-get update && apt-get install -y --no-install-recommends nginx-light apache2 && rm -rf /var/lib/apt/lists/* && \
    install-php-extensions gd mbstring intl pdo_mysql pdo_pgsql && \
    a2enmod proxy proxy_fcgi setenvif && \
    printf 'ServerName localhost\n' > /etc/apache2/conf-enabled/servername.conf && \
    : > /etc/apache2/ports.conf && \
    printf '<IfModule mpm_event_module>\nStartServers 2\nServerLimit 4\nThreadLimit 32\nThreadsPerChild 32\nMinSpareThreads 32\nMaxSpareThreads 96\nMaxRequestWorkers 128\nMaxConnectionsPerChild 0\n</IfModule>\n' > /etc/apache2/mods-enabled/mpm_event.conf
COPY performance.ini /usr/local/etc/php/conf.d/zzzz-tensekai-bench.ini
COPY fpm.conf /usr/local/etc/php-fpm.d/zzzz-benchmark.conf
COPY nginx.conf /etc/nginx/nginx.conf
COPY apache.conf /etc/apache2/sites-enabled/000-default.conf
WORKDIR /app
CMD ["sh","-ec","php-fpm -D; exec nginx -g 'daemon off;'"]
