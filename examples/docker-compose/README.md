# Tensekai Docker Compose — Classic local development

The example uses the public Docker Hub image `tensekai/tensekai:0.3.0-r2` (PHP 8.5.14).
The identical image is also available as `ghcr.io/tensekai/tensekai:0.3.0-r2`.
The [revision-2 smoke workflow](https://github.com/Tensekai/Tensekai/actions/runs/52344965165) verified this example on all six exact supported PHP images.
It is for one trusted application on a local Linux amd64 Docker engine;
published HTTP is bound to host loopback, not the public network.
The application root is mounted read-only, including the separate `htdocs` public directory.

From this directory:

```sh
docker compose pull
docker compose up -d
curl -f http://127.0.0.1:8080/
docker compose exec web /opt/tensekai/php-cli -v
docker compose logs web
docker compose down
```

Use a different supported exact image tag to select another PHP minor.
If the host port is occupied, change only its first port number (for example
`127.0.0.1:8081:8080`). See the [Docker manual](../../docs/manual/docker-candidate.md)
for prerequisites, exact tags, boundaries, upgrade, troubleshooting and framework use.
