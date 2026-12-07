"""Add only the Assistant GET/HEAD alias to an existing Caddy listener."""
import argparse
import grp
import json
import os
from pathlib import Path
import subprocess
import tempfile
import urllib.request


def route(port):
    if not 1024 <= port <= 65535:
        raise ValueError("invalid alias port")
    return f'''    # hennery-assistant-alias begin
    @hennery_assistant_alias {{
        path /assistant /assistant/
        method GET HEAD
    }}
    handle @hennery_assistant_alias {{
        reverse_proxy 127.0.0.1:{port} {{
            header_up -Cookie
            header_up -Authorization
        }}
    }}
    # hennery-assistant-alias end
'''


def candidate(base, backend_port, alias_port):
    block = route(alias_port)
    if "hennery-assistant-alias" in base:
        if base.count(block) != 1:
            raise ValueError("existing alias differs; inspect it")
        return base
    needle = f"    reverse_proxy 127.0.0.1:{backend_port} {{"
    if base.count(needle) != 1:
        raise ValueError("expected exactly one existing collector proxy")
    return base.replace(needle, block + needle, 1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--caddy", required=True)
    parser.add_argument("--base", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--caddy-user", default="caddy")
    parser.add_argument("--backend-port", type=int, default=7117)
    parser.add_argument("--alias-port", type=int, default=9088)
    parser.add_argument("--admin-port", type=int, default=2019)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    os.umask(0o027)
    base = Path(args.base).read_text()
    text = candidate(base, args.backend_port, args.alias_port)
    output = Path(args.output)
    fd, temporary = tempfile.mkstemp(dir=output.parent, prefix=".pending-")
    try:
        with os.fdopen(fd, "w") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.chown(temporary, -1, grp.getgrnam(args.caddy_user).gr_gid)
        os.chmod(temporary, 0o640)
        subprocess.run(["runuser", "-u", args.caddy_user, "--", args.caddy,
            "validate", "--adapter", "caddyfile", "--config", temporary], check=True, timeout=30)
        def adapted(path):
            result = subprocess.run([args.caddy, "adapt", "--adapter", "caddyfile", "--config", str(path)],
                check=True, capture_output=True, timeout=30)
            return json.loads(result.stdout)
        old, new = adapted(args.base), adapted(temporary)
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f"http://127.0.0.1:{args.admin_port}/config/", timeout=10) as response:
            active = json.loads(response.read(1024 * 1024))
        if active != old and active != new:
            raise ValueError("active Caddy config differs from the declared base; refusing to overwrite drift")
        os.replace(temporary, output)
        if args.apply and active != new:
            subprocess.run([args.caddy, "reload", "--adapter", "caddyfile", "--config", str(output),
                "--address", f"127.0.0.1:{args.admin_port}"], check=True, timeout=30)
        print("Assistant alias " + ("loaded without restart" if args.apply else "validated; no reload"))
    finally:
        Path(temporary).unlink(missing_ok=True)


if __name__ == "__main__":
    main()
