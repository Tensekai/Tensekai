# Local development image candidate. HTTP/PHP is handled by Tensekai itself.
# The transport-only TCP relay exposes its qualified loopback listener inside
# the container. Host publication should explicitly bind 127.0.0.1.
FROM ubuntu:24.04
ARG PHP_VERSION
ARG CORE_REVISION
LABEL org.opencontainers.image.title="Tensekai" org.opencontainers.image.revision=$CORE_REVISION org.tensekai.php.version=$PHP_VERSION org.opencontainers.image.description="Single-application local development runtime candidate"
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    ca-certificates libxml2 libssl3t64 libcurl4t64 libonig5 libicu74 libpq5 \
    libzip4t64 libjpeg-turbo8 libpng16-16t64 libfreetype6 libsodium23 libsqlite3-0 \
    zlib1g libstdc++6 socat tini passwd \
    && rm -rf /var/lib/apt/lists/*
COPY runtime/ /opt/tensekai/
COPY packaging/docker/entrypoint.sh /usr/local/bin/tensekai-container
COPY packaging/docker/server.toml /etc/tensekai/server.toml
RUN set -eu; cd /opt/tensekai; sha256sum -c release-manifest.sha256; \
    manifest=$(cut -d' ' -f1 release-manifest.sha256); \
    ./tensekai-kami installer check /opt/tensekai "$manifest" >/dev/null; \
    test "$(./tensekai-runtime --php-version)" = "$PHP_VERSION"; \
    ! ldd ./tensekai-runtime | grep 'not found'; \
    groupadd --gid 10001 tensekai; useradd --uid 10001 --gid 10001 --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin tensekai; \
    install -d -m 0755 /var/www/tensekai/htdocs /etc/tensekai; \
    case "$PHP_VERSION" in \
      8.1.*|8.2.*|8.3.*|8.4.*) test -f /opt/tensekai/opcache.so; printf '%s\n' 'zend_extension=/opt/tensekai/opcache.so' > /etc/tensekai/php.ini; cat /opt/tensekai/php.ini >> /etc/tensekai/php.ini ;; \
      *) test ! -e /opt/tensekai/opcache.so; cp /opt/tensekai/php.ini /etc/tensekai/php.ini ;; \
    esac; \
    ./php-cli -c /etc/tensekai/php.ini -r 'exit(PHP_ZTS && PHP_VERSION === $argv[1] && extension_loaded("Zend OPcache") ? 0 : 1);' -- "$PHP_VERSION"; \
    chmod 0555 /usr/local/bin/tensekai-container; chmod 0644 /etc/tensekai/php.ini /etc/tensekai/server.toml; \
    printf '%s\n' '<!doctype html><html><title>Tensekai</title><h1>Tensekai is ready</h1></html>' > /var/www/tensekai/htdocs/index.html
USER 10001:10001
WORKDIR /var/www/tensekai
EXPOSE 8080
STOPSIGNAL SIGTERM
ENTRYPOINT ["/usr/bin/tini","--","/usr/local/bin/tensekai-container"]
CMD ["/etc/tensekai/server.toml"]
