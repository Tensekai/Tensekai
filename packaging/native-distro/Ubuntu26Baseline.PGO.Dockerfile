FROM ubuntu:26.04@sha256:a8417def3fc37c2d8cf513fe69ef871d415a45a27847779fae461c5047710edd
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    build-essential pkg-config autoconf bison re2c curl ca-certificates xz-utils libxml2-dev libssl-dev libcurl4-openssl-dev libonig-dev libicu-dev libpq-dev postgresql-client libzip-dev libjpeg-dev libpng-dev libfreetype6-dev libsodium-dev libsqlite3-dev zlib1g-dev binutils wrk iproute2 time git python3 cmake clang file findutils diffutils patch && \
    printf 'int main(void){return 0;}\n' >/tmp/baseline.c && \
    gcc -O2 /tmp/baseline.c -o /tmp/baseline && \
    readelf -n /tmp/baseline | grep -F 'x86 ISA needed: x86-64-baseline' && \
    ! readelf -n /tmp/baseline | grep -Eq 'x86-64-v[234]' && \
    rm -f /tmp/baseline.c /tmp/baseline && rm -rf /var/lib/apt/lists/*
