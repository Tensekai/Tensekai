# Portable AppImage candidate

Local development only: no root, service installation, public listener, firewall change, or automatic start. The image includes the exact qualified PHP 8.5.14 PGO native runtime/CLI and its non-glibc shared dependencies. The host still requires a compatible x86_64 Linux ABI (Ubuntu 24.04 build); Linux kernel support for safe Isekai remains necessary. The [actual AppImage candidate CI](https://github.com/Tensekai/Tensekai/actions/runs/52147299434) verified creation without overwriting, stock Composer-installed Maseki, Classic and Isekai request reset (128 requests per mode), and bundled PHP. It used the official extraction fallback, not a privileged FUSE mount. Unverified distributions are not claimed.

After the final release publishes an image, typical usage:

    chmod +x Tensekai-8.5.14-x86_64.AppImage
    ./Tensekai-8.5.14-x86_64.AppImage init ./local-project
    ./Tensekai-8.5.14-x86_64.AppImage run ./local-project/server.toml

The generated application uses `app/htdocs`, a separate PHP INI, and loopback port 6100. For Composer use `Tensekai-8.5.14-x86_64.AppImage php <composer-path> ...`. To use an AppImage without FUSE, prefix the command with `APPIMAGE_EXTRACT_AND_RUN=1` as described in the [official AppImage documentation](https://docs.appimage.org/user-guide/troubleshooting/fuse.html). The normal native distro packages remain the production installation path. Bundled libraries and package copyright inventory are included; distribution-license obligations and final artifacts will be reviewed before publication. No AppImage is published by this candidate workflow.
