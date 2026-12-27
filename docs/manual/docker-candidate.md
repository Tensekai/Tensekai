# Docker local development image candidate

Unpublished engineering builds of the exact qualified native runtime and matching
PHP CLI for each PHP 8.1–8.6 minor. The default image will track qualified PHP
8.5; explicit exact-version tags and immutable digests will be released only
after the final core and image gates. PHP 8.1 is upstream end-of-life; support
labels must distinguish historical compatibility from maintained releases.

This single trusted local application profile runs as a non-root container user.
The native HTTP/PHP server listens on loopback in the container; a byte-only TCP
relay maps its qualified loopback listener to container port 8080. There is no
Nginx, HTTP reverse proxy, PHP-FPM or host PHP. It is a development convenience
and not a production benchmark topology. Bind published ports to the host's
loopback address. Isekai is advertised only if the actual default container
security and kernel qualification passes; never use a privileged container as
a shortcut. Do not expose an unreviewed local development image to the Internet.

After an image has passed and been published, the intended usage is:

    docker run --rm -p 127.0.0.1:8080:8080 <qualified-image>
    docker run --rm -p 127.0.0.1:8080:8080 --mount type=bind,source="$PWD",target=/var/www/tensekai,readonly <qualified-image>

Mount an application root with an htdocs public directory, or supply a custom
protected server configuration and mount. For PHP 8.1–8.4 the bundled exact
ABI OPcache module is loaded through the generated read-only INI; no arbitrary
host module is selected. The test checks real static, Classic and registered
Isekai requests, state reset, native PHP identity and non-root container setup.
No publication is performed by this workflow.
