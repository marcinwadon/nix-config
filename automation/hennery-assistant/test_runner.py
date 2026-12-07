from pathlib import Path
import queue
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
import urllib.error
import urllib.parse
import urllib.request

import runner as r


class TransportTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.config = {
            "origin": "https://collector.example",
            "endpoint": "https://collector.example/mcp/external/hennery",
            "credentials_file": str(self.directory / "auth.json"),
        }

    def test_locks_exclude_another_process_and_state_is_private(self):
        check_lock = """
import sys
import runner

try:
    with runner.lock(sys.argv[1]):
        raise SystemExit("acquired a lock held by another process")
except runner.Problem as error:
    if str(error) != "another_tick_is_running":
        raise
"""
        with r.lock(self.directory):
            subprocess.run([sys.executable, "-c", check_lock, str(self.directory)], check=True,
                timeout=5, cwd=Path(__file__).parent)
        r.save_json(self.directory / "state.json", {"saved": True})
        self.assertEqual((self.directory / "state.json").stat().st_mode & 0o777, 0o600)


    def test_credentials_reject_symlinks_and_world_readable_files(self):
        path = self.directory / "secret"
        path.write_text("{}")
        path.chmod(0o644)
        with self.assertRaises(r.Problem):
            r.read_json(path, private=True)
        link = self.directory / "link"
        link.symlink_to(path)
        with self.assertRaises(OSError):
            r.read_json(link, private=True)


    def test_uncertain_refresh_is_never_replayed(self):
        credentials = {"client_id": "fixture", "access_token": "secret-access", "refresh_token": "secret-refresh", "expires_at": 0}
        r.save_json(self.config["credentials_file"], credentials)
        calls = []
        def lost(*args, **kwargs):
            calls.append(True)
            raise r.Problem("network_result_unknown")
        client = r.Client(self.config, lost)
        with self.assertRaises(r.Problem):
            client.token()
        with self.assertRaisesRegex(r.Problem, "refresh_result_unknown"):
            r.Client(self.config, lost).token()
        self.assertEqual(len(calls), 1)


    def test_successful_refresh_rotates_credentials_privately(self):
        r.save_json(self.config["credentials_file"], {"client_id": "fixture", "access_token": "old", "refresh_token": "old-refresh", "expires_at": 0})
        client = r.Client(self.config, lambda *a, **k: {"access_token": "new", "refresh_token": "new-refresh", "expires_in": 900, "token_type": "Bearer"})
        self.assertEqual(client.token(), "new")
        self.assertNotIn("refresh_in_flight", r.read_json(self.config["credentials_file"]))


    def test_oauth_callback_checks_state_issuer_and_pkce_over_real_loopback(self):
        urls = queue.Queue()
        errors, exchanges, messages = [], [], []
        def capture(value, **kwargs):
            messages.append(str(value))
            if str(value).startswith("https://collector.example/oauth/"):
                urls.put(str(value))
        def transport(url, data, **kwargs):
            if url.endswith("/register"):
                return {"client_id": "fixture-client"}
            exchanges.append(data)
            return {"access_token": "fixture-access", "refresh_token": "fixture-refresh", "expires_in": 900, "token_type": "Bearer"}
        def worker():
            try:
                r.authorize(self.config, 0)
            except Exception as error:
                errors.append(error)
        with patch.object(r, "http_json", transport), patch("runner.print", capture, create=True):
            thread = threading.Thread(target=worker, daemon=True)
            thread.start()
            url = urls.get(timeout=5)
            authorization = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
            callback = authorization["redirect_uri"][0]
            for state, issuer in (("wrong", self.config["origin"]), (authorization["state"][0], "https://wrong.example")):
                with self.assertRaises(urllib.error.HTTPError):
                    urllib.request.urlopen(callback + "?" + urllib.parse.urlencode({"code": "fixture-code", "state": state, "iss": issuer}), timeout=5)
            self.assertFalse(Path(self.config["credentials_file"]).exists())
            port = urllib.parse.urlsplit(callback).port
            wrong_state = callback + "?" + urllib.parse.urlencode({"code": "fixture-code", "state": "wrong", "iss": self.config["origin"]})
            with self.assertRaisesRegex(r.Problem, "callback_rejected_or_listener_not_waiting"):
                r.relay_callback(self.config, wrong_state, port)
            self.assertFalse(Path(self.config["credentials_file"]).exists())
            final_url = callback + "?" + urllib.parse.urlencode({"code": "fixture-code", "state": authorization["state"][0], "iss": self.config["origin"]})
            self.assertEqual(r.relay_callback(self.config, final_url.removeprefix('http://'), port)["status"], "callback_forwarded")
            thread.join(timeout=5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])
        self.assertIn("Enable metadata, transcript access, session control and existing-session access.",
            "\n".join(messages))
        verifier = exchanges[0]["code_verifier"]
        challenge = r.base64.urlsafe_b64encode(r.hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
        self.assertEqual(challenge, authorization["code_challenge"][0])
        self.assertEqual(r.read_json(self.config["credentials_file"])["access_token"], "fixture-access")


    def test_callback_relay_refuses_other_destinations_issuers_and_ambiguous_values(self):
        base = 'http://localhost:8978/callback?'
        query = urllib.parse.urlencode({"code": "fixture-code", "state": "fixture-state", "iss": self.config["origin"]})
        invalid = [base.replace('localhost', 'remote.example')+query,
            base.replace('http:', 'https:')+query, base.replace(':8978', ':8979')+query,
            base.replace('/callback', '/other')+query, base.replace('localhost', 'user@localhost')+query,
            base+query+'&state=another', base+query+'&error=denied', base+query+'#fragment',
            base+query.replace('collector.example', 'other.example'), base+query+'\n',
            base+query+'&unknown=value', base+query.replace('fixture-state', '')]
        with patch.object(r.urllib.request, 'build_opener') as network:
            for url in invalid:
                with self.subTest(url=url), self.assertRaisesRegex(r.Problem, 'invalid_final_loopback_callback_url'):
                    r.relay_callback(self.config, url)
            network.assert_not_called()


if __name__ == "__main__":
    unittest.main()
