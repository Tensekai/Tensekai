#!/usr/bin/env python3
"""Exercise managed pin verification in the real satellite, without HTTP."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "target/release/tensekai-runtime"
OUT = ROOT / "benchmark-results/auto-registration"
def early_recipe():
    h=hashlib.sha256()
    def field(b):
        h.update(len(b).to_bytes(8,"big"))
        h.update(b)
    field(b"tensekai.wordpress.early.recipe.v1")
    for path in (
        "experiments/isekai-memory/retired-wordpress-adapter/src/Frontend.php",
        "experiments/isekai-memory/wordpress-early-bootstrap.php",
        "experiments/isekai-memory/wordpress-early-dispatch.php",
    ):
        field((ROOT/path).read_bytes())
    return h.hexdigest()


def exercise(binary, cli, out, listen, replacement=False, wordpress_root=None):
    """Return the untouched datagram and independently expected identities."""
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="tensekai-managed-pins-") as temp:
        app = Path(temp).resolve()
        public = app / "public"
        public.mkdir()
        marker = app / "never-run"
        entry = public / "index.php"
        valid = r"<?php \Tensekai\Runtime::run(static function(){return ['ready', 1];}, static function(){"
        valid += f"file_put_contents({json.dumps(str(marker))},'unexpected');" + "});"
        expected_state=["ready",1]
        if replacement:
            valid=valid.replace("return ['ready', 1];","return ['replacement', 2];")
            expected_state=["replacement",2]
        dynamic = valid.replace("static function(){return", f"static function(){{file_put_contents({json.dumps(str(marker))},'unexpected');return", 1)
        entry.write_text(valid)
        helper = app / "dependency.php"
        helper.write_text("<?php echo 'dependency';")
        (app / "Madosho").write_text("isekai=true")
        cfg = app / "managed.toml"
        (public / "alternate.php").write_text("<?php echo 'classic';")
        config_text = (
            f'[server]\nlisten="127.0.0.1:{listen}"\nphp_threads=1\nhosts=["scope.test"]\n'
            f'[application]\nroot={json.dumps(str(app))}\n'
            f'[php]\nini={json.dumps(str(ROOT / "php.ini"))}\nentrypoints=["/index.php"]\n'
        )
        hex_id = "a" * 64
        scope_id=os.urandom(32)
        source=hashlib.sha256(valid.encode()).digest()
        accepted=None
        for case, result in (("matching", "OK"), ("changed", "REFUSED"), ("disabled", "REFUSED"), ("dynamic", "OK"), ("profile", "OK"), ("profile-unpinned", "REFUSED"), ("profile-unrouted", "REFUSED")):
            cfg.write_text(config_text.replace('["/index.php"]', '["/alternate.php"]')
                           if case == "profile-unrouted" else config_text)
            helper.write_text("<?php echo 'dependency';")
            if wordpress_root is not None and case in ("profile","profile-unpinned","profile-unrouted"):
                entry.write_bytes((wordpress_root/"index.php").read_bytes())
            else:
                entry.write_text(dynamic if case == "dynamic" else valid)
            (app / "Madosho").write_text("isekai=false" if case == "disabled" else "isekai=true")
            profile = ""
            if case in ("profile","profile-unpinned","profile-unrouted"):
                recipe=early_recipe() if case!="profile-unpinned" else "0"*64
                profile=f'owner_profile="wordpress-early-frontend-v1"\nowner_recipe_sha256="{recipe}"\n'

            manifest = (
                f'schema=1\nrelease_sha256="{hex_id}"\nruntime_sha256="{hex_id}"\n'
                'entrypoint="public/index.php"\n'
                f'entrypoint_sha256="{hashlib.sha256(entry.read_bytes()).hexdigest()}"\n'
                f'{profile}'
                f'[dependencies]\n"dependency.php"="{hashlib.sha256(helper.read_bytes()).hexdigest()}"\n'
            )
            if case == "changed":
                helper.write_text("<?php echo 'changed';")
            fd = os.memfd_create("managed-scope", os.MFD_CLOEXEC | os.MFD_ALLOW_SEALING)
            with os.fdopen(fd, "w+b") as scope:
                scope.write(b"TNSCOPE2" + scope_id + manifest.encode())
                scope.flush()
                fcntl.fcntl(fd, fcntl.F_ADD_SEALS, fcntl.F_SEAL_WRITE | fcntl.F_SEAL_GROW | fcntl.F_SEAL_SHRINK | fcntl.F_SEAL_SEAL)
                master, satellite = socket.socketpair(socket.AF_UNIX, socket.SOCK_DGRAM)
                receive, offer = socket.socketpair(socket.AF_UNIX, socket.SOCK_DGRAM)
                log_path = out / f"managed-pins-{case}.log"
                with master, satellite, receive, offer, log_path.open("wb") as log, cli.open("rb") as parser:
                    env = dict(os.environ, TENSEKAI_HANDOFF_READY_ACK="1", TENSEKAI_MANAGED_SCOPE_FD=str(fd),
                               TENSEKAI_MANAGED_CLI_FD=str(parser.fileno()),TENSEKAI_MANAGED_PLAN_OFFER_FD=str(offer.fileno()))
                    proc = subprocess.Popen(
                        [binary, "--handoff-fd", str(satellite.fileno()), "--config", cfg],
                        env=env, pass_fds=(fd, satellite.fileno(), parser.fileno(), offer.fileno()), stdout=log, stderr=subprocess.STDOUT,
                    )
                    try:
                        expected = f"TENSEKAI_MANAGED_FILE_PINS_{result}" + (" inputs=sealed" if result == "OK" else "")
                        plan = {"matching": "TENSEKAI_MANAGED_NEUTRAL_PLAN_OK",
                                "dynamic": "TENSEKAI_MANAGED_NEUTRAL_PLAN_REFUSED",
                            "profile": "TENSEKAI_MANAGED_WORDPRESS_PROFILE_OFFERED"}.get(case)
                        deadline = time.monotonic() + 12
                        while time.monotonic() < deadline:
                            assert proc.poll() is None, log_path.read_text()
                            observed = log_path.read_text()
                            if expected in observed and (plan is None or plan in observed):
                                break
                            time.sleep(.03)
                        else:
                            raise AssertionError(log_path.read_text())
                        assert not marker.exists()
                        if case in ("matching","profile"):
                            receive.settimeout(2)
                            packet=receive.recv(8192)
                            assert packet[:8]==b"TNSPLAN1" and packet[8:40]==scope_id
                            assert packet[40:72]==hashlib.sha256(entry.read_bytes()).digest()
                            size=int.from_bytes(packet[72:74],"big")
                            assert len(packet)==74+size+32
                            assert hashlib.sha256(packet[:-32]).digest()==packet[-32:]
                            if case=="profile":
                                assert packet[74:-32]==b"TNSWPE1:"+early_recipe().encode("ascii")
                                assert "TENSEKAI_MANAGED_NEUTRAL_PLAN_OK" not in log_path.read_text()
                                if wordpress_root is not None:
                                    (out/"supervisor-wordpress-offer.bin").write_bytes(packet)
                                    (out/"supervisor-wordpress-expected.bin").write_bytes(
                                        scope_id+hashlib.sha256((wordpress_root/"index.php").read_bytes()).digest())

                            else:
                                assert json.loads(packet[74:-32])["state"]==expected_state
                                accepted=packet
                        else:
                            receive.settimeout(.2)
                            try:
                                packet=receive.recv(8192)
                            except TimeoutError:
                                packet=None
                            assert packet is None, "refused entrypoint published a plan"
                    finally:
                        if proc.poll() is None:
                            proc.send_signal(signal.SIGTERM)
                            try:
                                proc.wait(timeout=8)
                            except subprocess.TimeoutExpired:
                                proc.kill()
                                proc.wait()
        print("TENSEKAI_MANAGED_SATELLITE_PINS_OK")
        print("TENSEKAI_MANAGED_NEUTRAL_SEALED_PLAN_OK")
        print("TENSEKAI_MANAGED_PLAN_OFFER_SCOPED_OK")
        print("TENSEKAI_MANAGED_WORDPRESS_TYPED_OFFER_OK")
        print("TENSEKAI_MANAGED_WORDPRESS_RECIPE_PIN_OK")
        print("TENSEKAI_MANAGED_WORDPRESS_EFFECTIVE_ROUTE_OK")
        assert accepted is not None
        return accepted, scope_id, source


if __name__ == "__main__":
    with socket.socket() as listener:
        listener.bind(("127.0.0.1",0))
        port=listener.getsockname()[1]
    exercise(BIN,Path("/opt/tensekai-ci/php-cli"),OUT,port)
