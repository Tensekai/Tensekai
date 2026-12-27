FROM archlinux:base-devel
RUN pacman -Syu --noconfirm --needed clang gcc make autoconf bison re2c pkgconf openssl curl zlib oniguruma icu libxml2 postgresql-libs postgresql luajit libzip libjpeg-turbo libpng freetype2 libsodium sqlite git python xz tar cmake rust systemd shadow inetutils util-linux file findutils diffutils patch && pacman -Scc --noconfirm
