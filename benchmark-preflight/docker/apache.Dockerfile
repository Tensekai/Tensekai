FROM php:8.5.13-fpm-trixie
COPY --from=ghcr.io/mlocati/php-extension-installer:latest /usr/bin/install-php-extensions /usr/local/bin/install-php-extensions
RUN apt-get update && apt-get install -y --no-install-recommends apache2 && rm -rf /var/lib/apt/lists/* && \
    install-php-extensions gd mbstring intl pdo_mysql pdo_pgsql opcache && \
    a2enmod proxy proxy_fcgi setenvif && \
    printf 'ServerName localhost\n' > /etc/apache2/conf-enabled/servername.conf && \
    : > /etc/apache2/ports.conf && \
    printf '<IfModule mpm_event_module>\nStartServers 2\nServerLimit 4\nThreadLimit 32\nThreadsPerChild 32\nMinSpareThreads 32\nMaxSpareThreads 96\nMaxRequestWorkers 128\nMaxConnectionsPerChild 0\n</IfModule>\n' > /etc/apache2/mods-enabled/mpm_event.conf
WORKDIR /app
CMD ["sh","-ec","php-fpm -D; exec apache2ctl -D FOREGROUND"]
