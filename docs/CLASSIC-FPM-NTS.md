# Experimental standalone Classic via PHP-FPM NTS

This opt-in sends a site's approved PHP requests directly from Tensekai to a private
Unix socket served by an independently managed PHP-FPM pool. The pool can use a
PHP NTS build. No Nginx sidecar is involved. Without this option, embedded Classic
and Isekai are unchanged; this does not make the Tensekai binary itself an NTS build.

Start the FPM service first. Its socket and parent directory must be administrator
controlled and inaccessible to other tenants. Both processes must share the same
absolute application paths and execute only a trusted, administrator-deployed tree;
this mode does not implement race-free FPM execution across untrusted deploys.
Use a pool dedicated to this site, PHP's `security.limit_extensions = .php`,
`clear_env = yes`, and appropriate worker/time/memory limits in FPM.

```toml
[application]
root = "/srv/example"
public = "public"

[php]
classic_fpm_socket = "/run/php/example.sock"
entrypoints = ["/index.php"]
```

FPM owns its INI, workers, extensions and reloads. This prototype excludes
embedded PHP options, managed handoff, Isekai, embedded deploy control, and private
delivery. It uses the same approved document-root routes, a bounded request body,
a bounded buffered response, a fixed CGI allowlist, and one 60-second backend
deadline. It does not support arbitrary custom HTTP headers or streaming PHP
responses. Existing static HTTP, host/access rules and response policies remain
on the Tensekai side. Benchmark before drawing speed conclusions.
