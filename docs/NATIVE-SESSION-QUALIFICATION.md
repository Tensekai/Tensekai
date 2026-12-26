# Native PHP sessions in registered Isekai worlds (qualification candidate)

The normal buffered dispatcher does not initialize a native session context or SAPI headers for requests that do not call `session_start()`. Only a request using native PHP files sessions opens the extra lifecycle.

Initial qualified contract being tested:

- PHP 8.5.13 ZTS and the actual official Laravel/Symfony adapters.
- `session.save_handler=files`, cookies only, `session.use_strict_mode=1`, no trans-SID or custom handler.
- Configure `session.save_path` as an absolute, canonical existing directory owned by the unprivileged application identity with no group or other permissions (0700). The engine creates a separate 0700 namespace derived from the canonical public entrypoint; no shared default temporary store or cross-app cookie-ID lookup. Classic retains ordinary PHP behaviour.
- Configure session settings before request execution (INI or neutral bootstrap). Runtime changes to session INI and custom save handlers are rejected; the only initial supported `session_start` option is `read_and_close`. Ordinary generated cookies, session ID regeneration, session files, save/abort/close and request reset are tested.
- Native file locks use cooperative bounded waiting only on contention. No request replay; invalid, timed out or cancelled lock acquisition fails rather than accessing an unlocked file.
- The native shutdown callback boundary saves or aborts the session on the same world before adapter globals are restored. SAPI session cookies are merged without creating a second response, and native-state responses are private/no-store.
- No claim of generic native SAPI header callbacks, arbitrary native PHP session extensions, custom session handlers, generic session-store interoperability with Classic or arbitrary dynamic runtime configuration yet.

Do not publish compatibility until the actual per-framework concurrent cookie isolation fixture and matched performance gate pass. The preserved 957c Reactor/FIFO checkpoint is the cumulative reference.
