FROM php:8.5.13-apache-trixie
COPY --from=ghcr.io/mlocati/php-extension-installer:latest /usr/bin/install-php-extensions /usr/local/bin/install-php-extensions
RUN install-php-extensions gd mbstring intl pdo_mysql pdo_pgsql opcache && \
    printf 'ServerName localhost\n' > /etc/apache2/conf-enabled/servername.conf && \
    : > /etc/apache2/ports.conf && \
    printf '<IfModule mpm_prefork_module>\nStartServers 4\nMinSpareServers 4\nMaxSpareServers 4\nServerLimit 4\nMaxRequestWorkers 4\nMaxConnectionsPerChild 0\n</IfModule>\n' > /etc/apache2/mods-enabled/mpm_prefork.conf
WORKDIR /app
