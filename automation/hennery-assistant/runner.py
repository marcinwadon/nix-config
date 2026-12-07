"""Transport and checkpoint helpers for the persistent Hennery Assistant."""
import base64
import contextlib
import datetime as dt
import fcntl
import hashlib
import http.server
import json
import os
from pathlib import Path
import re
import secrets
import stat
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request


VERSION = "2025-11-25"
MAX_REPLY = 1024 * 1024
SCOPES = "hennery:discover hennery:sessions:read hennery:sessions:transcript hennery:sessions:control offline_access"


class Problem(Exception):
    """An operator-safe error code; never contains response bodies or tokens."""


def private_dir(path):
    path = Path(path)
    path.mkdir(parents=True, mode=0o700, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise Problem("state_directory_must_be_private_and_owned")
    return path


def read_json(path, default=None, private=False, max_bytes=MAX_REPLY):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        if default is not None:
            return default
        raise Problem("configuration_or_credentials_missing") from None
    with os.fdopen(fd) as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > max_bytes:
            raise Problem("invalid_json_file")
        if private and (info.st_uid != os.getuid() or info.st_mode & 0o077):
            raise Problem("credentials_must_be_private_and_owned")
        try:
            return json.load(stream)
        except (ValueError, UnicodeError):
            raise Problem("invalid_json_file") from None


def save_json(path, value):
    path = Path(path)
    private_dir(path.parent)
    fd, temporary = tempfile.mkstemp(prefix=".pending-", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temporary)


@contextlib.contextmanager
def lock(directory):
    path = private_dir(directory) / "runner.lock"
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Problem("another_tick_is_running") from None
        yield
    finally:
        os.close(fd)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def http_json(url, payload=None, headers=None, form=False):
    if urllib.parse.urlsplit(url).scheme != "https":
        raise Problem("https_required")
    body = None if payload is None else (
        urllib.parse.urlencode(payload).encode() if form else json.dumps(payload).encode()
    )
    request = urllib.request.Request(url, data=body, headers={
        "User-Agent": "hennery-assistant/1",
        "Accept": "application/json, text/event-stream",
        **({"Content-Type": "application/x-www-form-urlencoded" if form else "application/json"} if body is not None else {}),
        **(headers or {}),
    })
    # Never forward credentials through a redirect or an inherited proxy.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    try:
        with opener.open(request, timeout=25) as response:
            raw = response.read(MAX_REPLY + 1)
            if len(raw) > MAX_REPLY:
                raise Problem("response_too_large")
            if not response.headers.get("Content-Type", "").startswith("application/json"):
                raise Problem("non_json_response")
            return json.loads(raw)
    except urllib.error.HTTPError as error:
        raise Problem(f"http_{error.code}") from None
    except (urllib.error.URLError, TimeoutError, OSError):
        raise Problem("network_result_unknown") from None
    except (ValueError, UnicodeError):
        raise Problem("invalid_json_response") from None


class Client:
    def __init__(self, config, transport=http_json):
        self.config = config
        self.transport = transport
        self.serial = 0
        self.initialized = False

    def token(self):
        path = self.config["credentials_file"]
        credentials = read_json(path, private=True)
        if credentials.get("refresh_in_flight"):
            raise Problem("refresh_result_unknown_reauthorize")
        if credentials["expires_at"] > time.time() + 60:
            return credentials["access_token"]
        # A lost refresh response must not cause reuse of a consumed token.
        credentials["refresh_in_flight"] = True
        save_json(path, credentials)
        result = self.transport(self.config["origin"] + "/oauth/external/token", {
            "grant_type": "refresh_token", "client_id": credentials["client_id"],
            "refresh_token": credentials["refresh_token"], "resource": self.config["endpoint"],
        }, form=True)
        updated = token_result(result, credentials["client_id"])
        save_json(path, updated)
        return updated["access_token"]

    def rpc(self, method, params):
        self.serial += 1
        value = self.transport(self.config["endpoint"], {
            "jsonrpc": "2.0", "id": self.serial, "method": method, "params": params,
        }, headers={"Authorization": "Bearer " + self.token(), "MCP-Protocol-Version": VERSION})
        if value.get("id") != self.serial or "error" in value:
            raise Problem("mcp_protocol_error")
        return value["result"]

    def call(self, name, arguments=None):
        if not self.initialized:
            result = self.rpc("initialize", {"protocolVersion": VERSION, "capabilities": {},
                "clientInfo": {"name": "hennery-assistant", "version": "1"}})
            if result.get("protocolVersion") != VERSION:
                raise Problem("unsupported_mcp_version")
            self.initialized = True
        result = self.rpc("tools/call", {"name": name, "arguments": arguments or {}})
        if result.get("isError"):
            texts = [x.get("text", "") for x in result.get("content", []) if x.get("type") == "text"]
            code = texts[0] if texts else "tool_error"
            raise Problem(code if re.fullmatch(r"[a-z_]{1,80}", code) else "tool_error")
        try:
            return result["structuredContent"]["data"]
        except (KeyError, TypeError):
            raise Problem("invalid_mcp_result") from None


def token_result(result, client_id):
    if not all(isinstance(result.get(k), str) and result[k] for k in ("access_token", "refresh_token")):
        raise Problem("incomplete_oauth_result")
    lifetime = result.get("expires_in")
    if not isinstance(lifetime, int) or lifetime <= 0 or result.get("token_type", "").lower() != "bearer":
        raise Problem("invalid_oauth_result")
    return {"client_id": client_id, "access_token": result["access_token"],
        "refresh_token": result["refresh_token"], "expires_at": time.time() + lifetime}


def relay_callback(config, url, port=8978):
    """Relay a browser's final loopback URL to this machine's waiting PKCE flow."""
    try:
        if url.startswith(("localhost:", "127.0.0.1:", "[::1]:")):
            url = "http://" + url
        parsed = urllib.parse.urlsplit(url)
        query = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
        if (len(url) > 16000 or any(ord(char) < 33 for char in url)
            or parsed.scheme != "http" or parsed.hostname not in {"localhost", "127.0.0.1", "::1"}
            or parsed.username is not None or parsed.password is not None or parsed.fragment
            or not 1024 <= port <= 65535 or parsed.port != port or parsed.path != "/callback"
            or set(query) - {"code", "error", "error_description", "state", "iss"}
            or any(len(values) != 1 for values in query.values())
            or query.get("iss") != [config["origin"]] or not query.get("state", [""])[0]
            or (bool(query.get("code", [""])[0]) == bool(query.get("error", [""])[0]))):
            raise ValueError()
    except (ValueError, TypeError):
        raise Problem("invalid_final_loopback_callback_url") from None
    # Never contact a pasted host, follow redirects, use a proxy or print the code.
    # The waiting authorize() still validates state/issuer and retains the PKCE verifier.
    target = f"http://127.0.0.1:{port}/callback?" + urllib.parse.urlencode({name: values[0] for name, values in query.items()})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    try:
        with opener.open(target, timeout=10) as response:
            if response.status != 200 or response.read(256) != b"Authorization received. Return to your terminal.":
                raise Problem("callback_not_accepted")
    except (urllib.error.URLError, OSError):
        raise Problem("callback_rejected_or_listener_not_waiting") from None
    return {"status": "callback_forwarded", "next_action": "Return to the terminal running auth or setup; token exchange is verified there."}


def authorize(config, port):
    private_dir(Path(config["credentials_file"]).parent)
    redirect = f"http://localhost:{port}/callback"
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    expected_state = secrets.token_urlsafe(32)
    answer = {}

    class Callback(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            url = urllib.parse.urlsplit(self.path)
            query = urllib.parse.parse_qs(url.query)
            valid = (url.path == "/callback" and query.get("state") == [expected_state]
                and query.get("iss") == [config["origin"]])
            if valid and ("code" in query or "error" in query):
                answer.update(query)
            self.send_response(200 if valid else 400)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(b"Authorization received. Return to your terminal." if valid else b"Invalid callback.")

    # Bind before registration so another process cannot claim the callback port.
    with http.server.HTTPServer(("127.0.0.1", port), Callback) as server:
        redirect = f"http://localhost:{server.server_port}/callback"
        registration = http_json(config["origin"] + "/oauth/external/register", {
            "client_name": config.get("client_name", "Persistent Assistant"), "redirect_uris": [redirect],
            "token_endpoint_auth_method": "none", "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
        })
        client_id = registration["client_id"]
        parameters = {"response_type": "code", "client_id": client_id, "redirect_uri": redirect,
            "resource": config["endpoint"], "scope": SCOPES, "state": expected_state,
            "code_challenge": challenge, "code_challenge_method": "S256"}
        print("Open this URL in your browser and approve only the intended hat, host and workspace:", flush=True)
        print(config["origin"] + "/oauth/external/authorize?" + urllib.parse.urlencode(parameters), flush=True)
        instructions = (
            "Enable metadata, transcript access, session control and existing-session access. "
            "Limit the grant to the required hats, hosts and workspace roots. "
            "Review the expiry and session capacity before approving."
        )
        print(config.get("authorization_instructions", instructions), flush=True)
        print("This terminal waits for the localhost callback.", flush=True)
        server.timeout = 1
        deadline = time.monotonic() + 600
        while not answer and time.monotonic() < deadline:
            server.handle_request()
        if "code" not in answer:
            raise Problem("authorization_denied_or_timed_out")
        result = http_json(config["origin"] + "/oauth/external/token", {
            "grant_type": "authorization_code", "client_id": client_id, "redirect_uri": redirect,
            "resource": config["endpoint"], "code": answer["code"][0], "code_verifier": verifier,
        }, form=True)
        save_json(config["credentials_file"], token_result(result, client_id))
    print("Authorization saved privately. Run the preflight command.")


def parse_checkpoint(text, required_sources=()):
    matches = re.findall(r"```json\s*\n(.*?)\n```", text, re.S)
    if len(matches) != 1:
        raise Problem("report_checkpoint_missing_or_ambiguous")
    try:
        value = json.loads(matches[0])
    except ValueError:
        raise Problem("report_checkpoint_invalid") from None
    if (not isinstance(value, dict) or value.get("schema_version") != 1 or not isinstance(value.get("material_change"), bool)
        or not isinstance(value.get("summary"), str) or not isinstance(value.get("sources"), list)
        or not value["sources"] or not isinstance(value.get("items"), list)
        or len(value["items"]) > 120 or len(json.dumps(value).encode()) > 16000):
        raise Problem("report_checkpoint_invalid")
    try:
        if dt.datetime.fromisoformat(value["checked_at"]).tzinfo is None:
            raise ValueError()
        names = set()
        for source in value["sources"]:
            if source["status"] not in {"ok", "partial", "unavailable"} or not source["name"]:
                raise ValueError()
            if source["name"] in names or not isinstance(source["gap"], str):
                raise ValueError()
            names.add(source["name"])
            if source["status"] != "ok" and not source["gap"]:
                raise ValueError()
        if not set(required_sources).issubset(names):
            raise ValueError()
        for item in value["items"]:
            if item["status"] not in {"open", "waiting", "handled"} or not item["key"]:
                raise ValueError()
            if not isinstance(item["url"], str) or not isinstance(item["next_action"], str):
                raise ValueError()
    except (KeyError, TypeError, ValueError):
        raise Problem("report_checkpoint_invalid") from None
    return value


def material_change(previous, current):
    if previous is None or current["material_change"]:
        return True
    def comparable(checkpoint):
        return {
            "sources": sorted((s["name"], s["status"], s.get("gap", "")) for s in checkpoint["sources"]),
            "items": sorted((i["key"], i["status"], i["next_action"], str(i.get("deadline"))) for i in checkpoint["items"]),
        }
    return comparable(previous) != comparable(current)
