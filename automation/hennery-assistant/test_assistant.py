import copy
import http.server
import io
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock
import urllib.request
import urllib.error

import assistant as a
import alias
from runner import Problem, save_json
from store import Store, encoded


class Fake:
    def __init__(self):
        self.calls, self.operations, self.sessions = [], {}, {}
        self.lost = None
        self.running = False
        self.waiting = False
        self.watch_rows = []
        self.pages = {}

    def call(self, name, args=None):
        args = copy.deepcopy(args or {})
        self.calls.append((name, args))
        if name == "hennery_capabilities":
            return {"client_id": "grant", "read_metadata": True, "read_transcript": True, "execution": True,
                "existing_sessions": True, "expires_at": 9999999999,
                "hats": [{"hat_id": ident, "name": ident} for ident in ("assistant-hat", "personal", "work", "other-client")]}
        if name == "host_list":
            return {"hosts": [{"host_id": ident, "name": ident, "connected": True, "agents": ["claude", "codex"]} for ident in ("assistant-host", "personal-host", "work-host", "other-host")]}
        if name == "runtime_catalog":
            return {"fixture": True}
        if name == "tools/list":
            return {"tools": [{"name": name, "inputSchema": {"properties": {}, "required": []}}
                for name in a.READS | a.MUTATIONS | a.OPERATIONS | {"session_clone", "session_config"}]}
        if name in a.MUTATIONS | {"session_update"}:
            key = args["request_key"]
            if key not in self.operations:
                if name == "session_create":
                    sid = "s" + str(len(self.sessions) + 1)
                    own = args["host_id"] == "assistant-host"
                    self.sessions[sid] = {"session_id": sid, "host_id": args["host_id"],
                        "hat_id": "assistant-hat" if own else "personal", "cwd": args["cwd"],
                        "agent": args["agent"], "lifecycle": "attached", "open_turn_id": None,
                        "last_event_at": "t1"}
                else:
                    sid = args["session_id"]
                value = {"operation_id": "op" + str(len(self.operations) + 1), "session_id": sid,
                    "turn_id": "turn-fixture" if name == "session_prompt" else None,
                    "state": "running" if self.running and name == "session_prompt" else "completed", "outcome": "completed"}
                self.operations[key] = value
            if self.lost == name:
                self.lost = None
                raise Problem("network_result_unknown")
            return copy.deepcopy(self.operations[key])
        if name == "operation_get":
            if args["request_key"] not in self.operations:
                raise Problem("not_found")
            return copy.deepcopy(self.operations[args["request_key"]])
        if name == "session_get":
            return {"session": copy.deepcopy(self.sessions[args["session_id"]])}
        if name == "session_wait":
            value = next(x for x in self.operations.values() if x["operation_id"] == args["operation_id"])
            return {"operation": copy.deepcopy(value), "waiting_on_operator": self.waiting}
        if name == "session_list":
            return {"sessions": copy.deepcopy(self.watch_rows or list(self.sessions.values())), "next_cursor": None}
        if name == "session_read":
            return copy.deepcopy(self.pages[args["session_id"]])
        if name == "workspace_list":
            return {"roots": [{"host_id": args["host_id"], "root": "/"}]}
        raise AssertionError(name)


class Tests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.directory = Path(self.temp.name)
        self.config = {"origin": "https://collector.example", "endpoint": "https://collector.example/mcp/external/hennery",
            "state_dir": str(self.directory), "credentials_file": str(self.directory / "oauth.json"),
            "inbox_credentials_file": str(self.directory / "inbox.json"), "cwd": "/home/assistant/Projects/assistant",
            "host_id": "assistant-host", "hat_id": "assistant-hat", "agent": "codex", "agent_config": {"mode": "agent"}, "enabled": True,
            "workers": [{"host_id": "personal-host", "hat_id": "personal", "roots": ["/projects"], "agents": ["claude", "codex"]},
                {"host_id": "work-host", "hat_id": "work", "roots": ["/work"], "agents": ["claude"]}]}
        self.store = Store(self.directory)
        self.remote = Fake()
        self.engine = a.Engine(self.config, self.store, self.remote)
        self.proxy = a.Proxy(self.config, self.store, self.remote)

    def tearDown(self):
        self.temp.cleanup()

    def test_alias_preserves_existing_proxy_and_exposes_only_get_head(self):
        base = ':443 {\n    tls /cert /key\n    reverse_proxy 127.0.0.1:7117 {\n        header_up Hennery-Client-IP {http.request.remote.host}\n    }\n}\n'
        changed = alias.candidate(base, 7117, 9089)
        self.assertIn('method GET HEAD', changed)
        self.assertIn('header_up -Cookie', changed)
        self.assertIn('header_up -Authorization', changed)
        self.assertEqual(changed.replace(alias.route(9089), ''), base)
        self.assertEqual(alias.candidate(changed, 7117, 9089), changed)
        for ambiguous in ('', base + base, changed.replace(':9089', ':9090')):
            with self.assertRaises(ValueError):
                alias.candidate(ambiguous, 7117, 9089)

    def add_worker(self, sid="worker", host="personal-host", hat="personal", cwd="/projects/repo", agent="codex"):
        self.remote.sessions[sid] = {"session_id": sid, "host_id": host, "hat_id": hat, "cwd": cwd,
            "agent": agent, "lifecycle": "attached", "open_turn_id": None, "last_event_at": "t1"}
        return sid

    def create_worker(self, request_key="job-1", phase="analysis"):
        return self.proxy.call("session_create", {"request_key": request_key, "host_id": "personal-host",
            "cwd": "/projects/repo", "agent": "codex", "work_phase": phase})["session_id"]

    def test_worker_followup_requires_its_create_receipt_even_in_same_workspace(self):
        review = self.create_worker("review")
        diagnostics = self.create_worker("diagnostics")
        self.add_worker("existing")
        for sid, owner in [(review, "diagnostics"), (diagnostics, "review"), ("existing", "review")]:
            with self.assertRaisesRegex(Problem, "worker_task_session_mismatch"):
                self.proxy.call("session_prompt", {"session_id": sid, "worker_request_key": owner,
                    "request_key": "wrong-target", "text": "Read current resource usage"})
        with self.assertRaisesRegex(Problem, "worker_create_request_key_required"):
            self.proxy.call("session_prompt", {"session_id": review, "request_key": "missing", "text": "Continue"})
        self.assertFalse(any(name == "session_prompt" for name, _ in self.remote.calls))

    def test_worker_phase_is_fixed_and_included_in_every_prompt(self):
        sid = self.create_worker()
        with self.assertRaisesRegex(Problem, "request_key_conflict"):
            self.create_worker(phase="publication")
        for n in range(2):
            self.proxy.call("session_prompt", {"session_id": sid, "worker_request_key": "job-1",
                "request_key": f"prompt-{n}", "text": "Inspect the current repository."})
            _, sent = self.remote.calls[-1]
            self.assertIn("Do not change files", sent["text"])
            self.assertIn("external records", sent["text"])
            self.assertIn("Inspect the current repository.", sent["text"])
            self.assertNotIn("worker_request_key", sent)
        self.assertNotIn("work_phase", next(args for name, args in self.remote.calls if name == "session_create"))

    def test_close_only_uses_own_task_receipt_and_requires_an_idle_worker(self):
        sid = self.create_worker()
        self.remote.sessions[sid]["open_turn_id"] = "active"
        args = {"session_id": sid, "worker_request_key": "job-1", "request_key": "close-review"}
        with self.assertRaisesRegex(Problem, "worker_turn_still_running"):
            self.proxy.call("session_close", args)
        self.remote.sessions[sid]["open_turn_id"] = None
        self.remote.sessions[sid]["work"] = {"queue": {"operator": 1}}
        with self.assertRaisesRegex(Problem, "worker_work_still_queued"):
            self.proxy.call("session_close", args)
        self.remote.sessions[sid]["work"]["queue"]["operator"] = 0
        self.add_worker("existing")
        with self.assertRaisesRegex(Problem, "worker_task_session_mismatch"):
            self.proxy.call("session_close", dict(args, session_id="existing"))
        self.assertFalse(any(name == "session_close" for name, _ in self.remote.calls))
        self.proxy.call("session_close", args)
        self.assertEqual(self.remote.calls[-1][1]["session_id"], sid)
        self.assertNotIn("worker_request_key", self.remote.calls[-1][1])

    def test_supervisor_does_not_readmit_unscoped_legacy_worker_prompt(self):
        sid = self.add_worker()
        self.store.worker_reserve("legacy-prompt", "session_prompt",
            {"session_id": sid, "request_key": "aw:legacy-prompt", "text": "Old prompt"})
        self.engine.worker_events()
        self.assertEqual(self.store.worker("legacy-prompt")["error"], "worker_create_request_key_required")
        self.assertFalse(any(name == "session_prompt" for name, _ in self.remote.calls))

    def test_supervisor_preserves_admitted_legacy_operation(self):
        sid = self.add_worker()
        args = {"session_id": sid, "request_key": "aw:legacy-prompt", "text": "Old prompt"}
        self.store.worker_reserve("legacy-prompt", "session_prompt", args)
        receipt = self.remote.call("session_prompt", args)
        self.remote.calls.clear()
        self.engine.worker_events()
        self.assertEqual(json.loads(self.store.worker("legacy-prompt")["receipt"]), receipt)
        self.assertFalse(any(name == "session_prompt" for name, _ in self.remote.calls))

    def test_supervisor_recovery_reuses_bound_wire_prompt(self):
        sid = self.create_worker()
        args = {"session_id": sid, "worker_request_key": "job-1", "request_key": "prompt",
            "text": "Inspect the current repository."}
        with mock.patch.object(self.remote, "call", side_effect=[
                {"session": self.remote.sessions[sid]}, Problem("network_result_unknown")]) as before_admission:
            with self.assertRaisesRegex(Problem, "network_result_unknown"):
                self.proxy.call("session_prompt", args)
        first_wire_args = before_admission.call_args.args[1]
        self.engine.worker_events()
        calls = [sent for name, sent in self.remote.calls if name == "session_prompt"]
        self.assertEqual(calls, [first_wire_args])
        self.assertEqual(self.store.worker("prompt")["state"], "completed")

    def test_mcp_worker_task_fields_are_required_and_checked(self):
        tools = a.rpc_reply(self.proxy, {"id": 1, "method": "tools/list"})["result"]["tools"]
        schemas = {tool["name"]: tool["inputSchema"] for tool in tools}
        self.assertEqual(schemas["session_create"]["properties"]["work_phase"]["enum"],
            ["analysis", "implementation", "publication"])
        self.assertIn("work_phase", schemas["session_create"]["required"])
        for name in ("session_prompt", "session_close"):
            self.assertIn("worker_request_key", schemas[name]["required"])
        with self.assertRaisesRegex(Problem, "worker_phase_required"):
            self.create_worker(phase="analysis-and-edit")
        self.assertFalse(any(name == "session_create" for name, _ in self.remote.calls))

    def test_inbox_keys_are_idempotent_and_changed_payload_conflicts(self):
        first = self.store.enqueue("message-1", "Hello")
        self.assertEqual(self.store.enqueue("message-1", "Hello")["id"], first["id"])
        with self.assertRaisesRegex(Problem, "request_key_conflict"):
            self.store.enqueue("message-1", "Different")

    def test_cancelled_and_undelivered_inbox_do_not_block_later_messages(self):
        for state in ("cancelled", "not_delivered"):
            row = self.store.enqueue(state, "Test")
            self.store.inbox_receipt(row["id"], {"state": state})
        self.store.enqueue("next", "Continue")
        self.assertEqual(self.store.next_inbox()["request_key"], "next")

    def test_only_worker_and_watch_inbox_kinds_use_the_automation_grant(self):
        config = dict(self.config, automation_inbox={"grant_id": "automation", "credentials_file": "/private/token.json"})
        engine = a.Engine(config, self.store, self.remote)
        automation = Fake()
        for kind in ("user", "startup", "worker", "watch"):
            self.store.enqueue(kind, "Assistant inbox source: worker. Example.", kind)
        with mock.patch.object(engine, "automation_remote", return_value=automation) as connect:
            for kind in ("user", "startup", "worker", "watch"):
                engine.dispatch({"session_id": "root"})
        self.assertEqual(connect.call_args_list, [mock.call("automation"), mock.call("automation")])
        for remote, kinds in ((self.remote, ["user", "startup"]), (automation, ["worker", "watch"])):
            self.assertEqual([name for name, _ in remote.calls], ["session_prompt", "session_prompt"])
            for (_, args), kind in zip(remote.calls, kinds):
                self.assertTrue(args["text"].startswith(f"Assistant inbox source: {kind}."))
                self.assertEqual(args["session_id"], "root")
                self.assertNotIn("automation_grant_id", args)

    def test_automation_retry_and_receipt_stay_on_the_original_grant(self):
        config = dict(self.config, automation_inbox={"grant_id": "automation", "credentials_file": "/private/token.json"})
        engine = a.Engine(config, self.store, self.remote)
        automation = Fake()
        automation.lost, automation.running = "session_prompt", True
        self.store.enqueue("report", "New result", "worker")
        metadata = {"session_id": "root"}
        with mock.patch.object(engine, "automation_remote", return_value=automation):
            self.assertEqual(engine.dispatch(metadata)["code"], "network_result_unknown")
        blocked = self.store.inbox("report")
        self.assertEqual(blocked["state"], "automation_blocked")
        self.assertIsNone(blocked["receipt"])
        self.assertEqual(json.loads(blocked["command"])["automation_grant_id"], "automation")
        retry_at = blocked["updated_at"] + 61
        for changed in (self.config, dict(config, automation_inbox={**config["automation_inbox"], "grant_id": "new"})):
            restarted = a.Engine(changed, Store(self.directory), self.remote)
            with mock.patch("store.time.time", return_value=retry_at):
                self.assertEqual(restarted.dispatch(metadata)["status"], "idle")
        restarted = a.Engine(config, Store(self.directory), self.remote)
        with mock.patch.object(restarted, "automation_remote", return_value=automation):
            self.assertEqual(restarted.dispatch(metadata)["status"], "idle")
            with mock.patch("store.time.time", return_value=retry_at):
                restarted.dispatch(metadata)
                restarted.dispatch(metadata)
        self.assertEqual(automation.calls[0], automation.calls[1])
        self.assertEqual([name for name, _ in automation.calls],
            ["session_prompt", "session_prompt", "session_wait", "operation_get", "session_wait"])
        self.assertEqual(len(automation.operations), 1)
        self.assertEqual(self.remote.calls, [])

    def test_removed_automation_grant_preserves_receipt_and_does_not_block_user(self):
        queued = self.store.enqueue("watch", "Outstanding report", "watch")
        self.store.inbox_command(queued["id"], {"request_key": "prior", "session_id": "root",
            "text": "Stored command", "automation_grant_id": "automation"})
        receipt = {"operation_id": "op", "session_id": "root", "state": "running"}
        self.store.inbox_receipt(queued["id"], receipt)
        self.store.enqueue("next-watch", "Later report", "watch")
        user = self.store.enqueue("user", "Check parser fixtures")
        metadata = {"session_id": "root"}
        self.assertEqual(self.engine.dispatch(metadata)["code"], "pending_inbox_automation_grant_changed")
        self.assertEqual(self.engine.dispatch(metadata)["inbox_id"], user["id"])
        self.assertEqual(self.store.blocked_automation_inbox_count(), 1)
        self.assertEqual(json.loads(self.store.inbox("watch")["receipt"]), receipt)
        self.assertEqual(self.store.inbox("next-watch")["state"], "queued")
        self.assertEqual(len(self.remote.calls), 1)
        self.assertIn("Check parser fixtures", self.remote.calls[0][1]["text"])

    def test_saturated_automation_inbox_preserves_pinned_rows_and_accepts_user_input(self):
        for index in range(100):
            key = f"watch:{index}"
            row = self.store.enqueue(key, "Report", "watch")
            self.store.inbox_command(row["id"], {"request_key": key, "session_id": "root",
                "text": "Stored command", "automation_grant_id": "original"})
            if index < 99:
                self.store.defer_automation_inbox(row["id"], "http_401")
        first = self.store.inbox("watch:0")
        with self.assertRaisesRegex(Problem, "assistant_inbox_full"):
            self.store.enqueue("next-watch", "Later report", "watch")
        user = self.store.enqueue("user", "Check parser fixtures")
        self.assertEqual(self.engine.dispatch({"session_id": "root"})["inbox_id"], user["id"])
        self.assertEqual(self.store.inbox("watch:0"), first)
        self.assertEqual(self.store.blocked_automation_inbox_count(), 99)

    def test_preexisting_automation_command_keeps_using_the_primary_grant(self):
        row = self.store.enqueue("existing-watch", "New report", "watch")
        self.store.inbox_command(row["id"], {"request_key": "prior", "session_id": "root", "text": "Stored command"})
        config = dict(self.config, automation_inbox={"grant_id": "automation", "credentials_file": "/private/token.json"})
        engine = a.Engine(config, self.store, self.remote)
        with mock.patch.object(engine, "automation_remote") as connect:
            engine.dispatch({"session_id": "root"})
        connect.assert_not_called()
        self.assertEqual(self.remote.calls[0][1]["request_key"], "prior")

    def test_automation_preflight_requires_a_separate_exact_grant(self):
        config = dict(self.config, automation_inbox={"grant_id": "automation", "credentials_file": "/private/token.json"})
        engine = a.Engine(config, self.store, self.remote)
        remote = mock.Mock()
        caps = {"client_id": "automation", "execution": True, "existing_sessions": True, "scope": {
            "hat_ids": ["assistant-hat"], "all_hats": False, "all_hosts": False,
            "roots": [{"host_id": "assistant-host", "root": config["cwd"]}]}}
        with mock.patch.object(engine, "automation_remote", return_value=remote):
            remote.call.return_value = caps
            self.assertEqual(engine.preflight()["status"], "ready")
            for invalid in (
                {**caps, "client_id": "grant"}, {**caps, "existing_sessions": False},
                {**caps, "scope": {**caps["scope"], "all_hosts": True}},
                {**caps, "scope": {**caps["scope"], "roots": [{"host_id": "assistant-host", "root": "/"}]}},
            ):
                remote.call.return_value = invalid
                with self.assertRaisesRegex(Problem, "assistant_automation_inbox_grant_requires_exact"):
                    engine.preflight()

    def test_automation_remote_checks_the_configured_grant_before_sending(self):
        token_file = self.directory / "automation.json"
        token = "hnry_external_" + "a" * 64
        save_json(token_file, {"token": token})
        config = dict(self.config, automation_inbox={"grant_id": "automation", "credentials_file": str(token_file)})
        engine = a.Engine(config, self.store, self.remote)
        remote = engine.automation_remote("automation")

        def transport(url, payload, headers):
            self.assertEqual(headers["Authorization"], "Bearer " + token)
            if payload["method"] == "initialize":
                result = {"protocolVersion": a.runner.VERSION}
            else:
                self.assertEqual(payload["params"]["name"], "hennery_capabilities")
                result = {"structuredContent": {"data": {"client_id": "different"}}}
            return {"id": payload["id"], "result": result}

        remote.client.transport = transport
        with self.assertRaisesRegex(Problem, "assistant_grant_changed"):
            remote.call("session_prompt", {"session_id": "root"})

    def test_automation_remote_uses_one_bearer_when_the_file_changes_during_dispatch(self):
        token_file = self.directory / "automation.json"
        token, replacement = ("hnry_external_" + char * 64 for char in "ab")
        save_json(token_file, {"token": token})
        config = dict(self.config, automation_inbox={"grant_id": "automation", "credentials_file": str(token_file)})
        engine = a.Engine(config, self.store, self.remote)
        remote = engine.automation_remote("automation")

        def transport(url, payload, headers):
            self.assertEqual(headers["Authorization"], "Bearer " + token)
            if payload["method"] == "initialize":
                result = {"protocolVersion": a.runner.VERSION}
            else:
                tool = payload["params"]["name"]
                if tool == "hennery_capabilities":
                    save_json(token_file, {"token": replacement})
                value = {"client_id": "automation"} if tool == "hennery_capabilities" else {"state": "completed"}
                result = {"structuredContent": {"data": value}}
            return {"id": payload["id"], "result": result}

        remote.client.transport = transport
        self.assertEqual(remote.call("session_prompt", {"session_id": "root"})["state"], "completed")
        self.assertEqual(engine.automation_remote("automation").client.token(), replacement)

    def test_automation_credential_cannot_alias_ingress_or_replace_a_static_token(self):
        path = self.directory / "config.json"
        ingress = Path(self.config["inbox_credentials_file"])
        save_json(ingress, {"token": "local-secret"})
        hardlink = self.directory / "hardlink.json"
        os.link(ingress, hardlink)
        for alias in (self.config["credentials_file"], str(ingress), str(hardlink)):
            config = dict(self.config, automation_inbox={"grant_id": "automation", "credentials_file": alias})
            save_json(path, config)
            with self.assertRaisesRegex(Problem, "invalid_automation_inbox_configuration"):
                a.load_config(path)
        token_file = self.directory / "automation.json"
        save_json(token_file, {"token": "local-secret"})
        config = dict(self.config, automation_inbox={"grant_id": "automation", "credentials_file": str(token_file)})
        save_json(path, config)
        engine = a.Engine(a.load_config(path), self.store, self.remote)
        with self.assertRaisesRegex(Problem, "invalid_automation_inbox_token"):
            engine.automation_remote("automation")

    def test_configure_resolves_only_unique_consented_names_and_pins_grant(self):
        config = dict(self.config, enabled=False, host_name="assistant-host", hat_name="assistant-hat",
            worker_templates=[{"host_id": "work-host", "hat_name": "work", "roots": ["/work"], "agents": ["claude"]}])
        result = a.configured(config, self.remote)
        self.assertEqual(result["approved_grant_id"], "grant")
        self.assertEqual(result["workers"][0]["hat_id"], "work")
        self.assertEqual(a.Engine(result, self.store, self.remote).preflight()["status"], "ready")
        with self.assertRaisesRegex(Problem, "missing_or_ambiguous"):
            a.configured(dict(config, hat_name="unconsented"), self.remote)
        with self.assertRaisesRegex(Problem, "disable_controller"):
            a.configured(dict(config, enabled=True), self.remote)

    def test_remote_pins_the_grant_not_the_oauth_registration_id(self):
        save_json(self.config['credentials_file'], {'client_id':'different-oauth-registration'})
        config = dict(self.config, approved_grant_id='grant')
        with mock.patch.object(a.runner, 'Client', return_value=self.remote):
            remote = a.Remote(config)
            self.assertEqual(remote.call('hennery_capabilities')['client_id'], 'grant')
            self.assertTrue(remote.call('host_list')['hosts'])
        self.assertEqual([name for name, _ in self.remote.calls], ['hennery_capabilities','hennery_capabilities','host_list'])

    def test_remote_rechecks_the_authenticated_grant_before_each_operation(self):
        config = dict(self.config, approved_grant_id='grant')
        with mock.patch.object(a.runner, 'Client', return_value=self.remote):
            remote = a.Remote(config)
            remote.call('host_list')
            prior = self.remote.call
            def changed(name, args=None):
                value = prior(name, args)
                if name == 'hennery_capabilities':
                    value['client_id'] = 'another-grant'
                return value
            self.remote.call = changed
            with self.assertRaisesRegex(Problem, 'assistant_grant_changed'):
                remote.call('host_list')
        self.assertEqual(sum(name == 'host_list' for name, _ in self.remote.calls), 1)

    def test_database_private_and_survives_reopen(self):
        self.store.enqueue("message-1", "Hello")
        other = Store(self.directory)
        self.assertEqual(other.next_inbox()["body"], "Hello")
        self.assertEqual(self.store.path.stat().st_mode & 0o777, 0o600)

    def test_concurrent_first_open_from_supervisor_cli_and_mcp(self):
        directory = self.directory / "concurrent"
        code = "import assistant,sys; from store import Store; sys.stdin.read(1); s=Store(sys.argv[1]); s.enqueue('same','Hello'); print(s.get('installation'))"
        children = [subprocess.Popen([sys.executable, "-c", code, str(directory)],
            cwd=Path(__file__).parent, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE) for _ in range(8)]
        for child in children:
            child.stdin.write(b"\n")
            child.stdin.flush()
        results = [child.communicate(timeout=15) for child in children]
        for child, (_, error) in zip(children, results):
            self.assertEqual(child.returncode, 0, error.decode())
        self.assertEqual(len({out for out, _ in results}), 1)
        with Store(directory).db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM inbox").fetchone()[0], 1)

    def test_failed_write_rolls_back(self):
        with self.assertRaises(RuntimeError):
            with self.store.db(True) as db:
                db.execute("INSERT INTO meta VALUES('partial','{}')")
                raise RuntimeError("crash")
        self.assertIsNone(self.store.get("partial"))

    def test_database_symlink_is_refused(self):
        sub = self.directory / "sub"
        sub.mkdir(mode=0o700)
        (sub / "assistant.sqlite").symlink_to(self.store.path)
        with self.assertRaisesRegex(Problem, "database_must_be_private"):
            Store(sub)

    def test_brief_and_commitments_use_version_guards_and_write_receipts(self):
        args = {"request_key": "brief-1", "expected_version": 0, "text": "Waiting on one review."}
        result = self.proxy.call("assistant_brief_set", args)
        self.assertEqual(result, self.proxy.call("assistant_brief_set", args))
        with self.assertRaisesRegex(Problem, "version_conflict"):
            self.proxy.call("assistant_brief_set", dict(args, request_key="brief-2"))
        commitment = {"request_key": "commitment-1", "id": "release", "expected_version": 0,
            "commitment": {"summary": "Qualify release", "status": "open", "next_action": "Read CI"}}
        self.proxy.call("assistant_commitment_set", commitment)
        done = copy.deepcopy(commitment)
        done.update(request_key="commitment-2", expected_version=1)
        done["commitment"]["status"] = "done"
        with self.assertRaisesRegex(Problem, "completion_requires_evidence"):
            self.proxy.call("assistant_commitment_set", done)
        done["commitment"]["evidence"] = "https://code.example/run/123"
        self.assertEqual(self.proxy.call("assistant_commitment_set", done)["status"], "done")

    def test_root_admission_response_loss_reuses_same_session(self):
        self.remote.lost = "session_create"
        with self.assertRaisesRegex(Problem, "network_result_unknown"):
            self.engine.tick()
        first = self.remote.calls[-1]
        reopened = a.Engine(self.config, Store(self.directory), self.remote)
        reopened.tick()
        calls = [call for call in self.remote.calls if call[0] == "session_create"]
        self.assertEqual(calls, [first, first])
        self.assertEqual(len(self.remote.sessions), 1)

    def test_history_reads_only_preserved_assistant_conversations_and_rechecks_identity(self):
        self.engine.tick()
        old = self.store.get("root")["session_id"]
        self.engine.rotate("Maintain context")
        self.engine.tick()
        current = self.store.get("root")["session_id"]
        self.remote.pages[old] = {"items": [{"kind": "message", "text": "Earlier decision"}]}
        self.assertEqual(self.proxy.call("assistant_history", {"session_id": old}), self.remote.pages[old])
        for sid in (current, "unrelated"):
            with self.assertRaisesRegex(Problem, "not_a_preserved"):
                self.proxy.call("assistant_history", {"session_id": sid})
        self.remote.sessions[old]["hat_id"] = "work"
        with self.assertRaisesRegex(Problem, "hat_or_workspace_mismatch"):
            self.proxy.call("assistant_history", {"session_id": old})

    def test_prompt_response_loss_binds_exact_command_before_dispatch(self):
        self.remote.lost = "session_prompt"
        with self.assertRaises(Problem):
            self.engine.tick()
        command = json.loads(self.store.next_inbox()["command"])
        changed = dict(self.config, agent_config={"mode": "read-only"})
        a.Engine(changed, Store(self.directory), self.remote).tick()
        calls = [args for name, args in self.remote.calls if name == "session_prompt"]
        self.assertEqual(calls, [command, command])

    def test_restart_and_parking_keep_one_conversation(self):
        self.engine.tick()
        sid = self.store.get("root")["session_id"]
        self.remote.sessions[sid]["lifecycle"] = "parked"
        self.store.enqueue("user-1", "What is pending?")
        a.Engine(self.config, Store(self.directory), self.remote).tick()
        self.assertEqual(self.store.get("root")["session_id"], sid)
        self.assertEqual(len(self.remote.sessions), 1)
        self.assertEqual(self.remote.calls[-1][1]["session_id"], sid)

    def test_rotation_retains_history_brief_commitments_and_uses_new_generation(self):
        self.engine.tick()
        old = self.store.get("root")["session_id"]
        self.proxy.call("assistant_brief_set", {"request_key": "brief-1", "expected_version": 0, "text": "Continue tomorrow"})
        self.engine.rotate("Context maintenance")
        self.engine.tick()
        root = self.store.get("root")
        self.assertNotEqual(root["session_id"], old)
        self.assertEqual(root["history"][0]["session_id"], old)
        self.assertEqual(self.store.brief()["text"], "Continue tomorrow")
        self.assertIn(old, root["seed"])

    def test_rotation_cannot_hide_uncertain_or_running_input(self):
        self.remote.running = True
        self.engine.tick()
        with self.assertRaisesRegex(Problem, "settle_pending_inbox"):
            self.engine.rotate("Try again")
        count = len(self.remote.operations)
        self.remote.waiting = True
        self.assertEqual(self.engine.tick()["status"], "waiting_on_operator")
        self.assertEqual(len(self.remote.operations), count)

    def test_root_hat_reassignment_stops_new_prompts(self):
        self.engine.tick()
        root = self.store.get("root")
        self.remote.sessions[root["session_id"]]["hat_id"] = "work"
        self.store.enqueue("user-1", "New task")
        count = len([x for x in self.remote.calls if x[0] == "session_prompt"])
        with self.assertRaisesRegex(Problem, "hat_or_workspace_mismatch"):
            self.engine.tick()
        self.assertEqual(len([x for x in self.remote.calls if x[0] == "session_prompt"]), count)

    def test_explicit_close_does_not_silently_create_another_conversation(self):
        self.engine.tick()
        self.remote.sessions[self.store.get("root")["session_id"]]["lifecycle"] = "closed"
        with self.assertRaisesRegex(Problem, "assistant_closed"):
            self.engine.tick()
        self.assertEqual(len(self.remote.sessions), 1)

    def test_proxy_cannot_control_or_read_its_own_host_and_hat(self):
        self.engine.tick()
        own = self.store.get("root")["session_id"]
        for name in ("session_get", "session_read", "session_close", "session_prompt"):
            with self.assertRaises(Problem):
                self.proxy.call(name, {"session_id": own, "request_key": "self"})
        with self.assertRaises(Problem):
            self.proxy.call("session_create", {"host_id": "assistant-host", "cwd": self.config["cwd"], "agent": "codex", "request_key": "self-create"})

    def test_worker_paths_are_segment_bound_and_runtime_policy_is_enforced(self):
        for path in ("/projects-other", "/projects/../outside", "/outside"):
            with self.assertRaises(Problem):
                self.proxy.call("session_create", {"host_id": "personal-host", "cwd": path, "agent": "codex", "request_key": "outside"})
        with self.assertRaisesRegex(Problem, "runtime_not_allowed"):
            self.proxy.call("session_create", {"host_id": "work-host", "cwd": "/work/repo", "agent": "codex", "request_key": "wrong-runtime"})

    def test_existing_worker_session_reassignment_is_checked_every_time(self):
        sid = self.add_worker()
        self.proxy.call("session_get", {"session_id": sid})
        self.remote.sessions[sid]["hat_id"] = "other-client"
        with self.assertRaisesRegex(Problem, "outside_configured"):
            self.proxy.call("session_prompt", {"session_id": sid, "text": "Continue", "request_key": "moved"})

    def test_listing_filters_unauthorized_sessions_without_losing_cursor(self):
        self.add_worker()
        self.add_worker("other", hat="other-client")
        self.add_worker("own", host="assistant-host", hat="assistant-hat", cwd=self.config["cwd"])
        value = self.proxy.call("session_list", {})
        self.assertEqual([x["session_id"] for x in value["sessions"]], ["worker"])
        self.assertTrue(value["filtered_to_worker_policy"])

    def test_host_inventory_and_workspaces_respect_local_policy(self):
        hosts = self.proxy.call("host_list", {})["hosts"]
        self.assertNotIn("assistant-host", [h["host_id"] for h in hosts])
        self.assertEqual(next(h for h in hosts if h["host_id"] == "work-host")["agents"], ["claude"])
        roots = self.proxy.call("workspace_list", {"host_id": "personal-host"})["roots"]
        self.assertEqual(roots[0]["root"], "/projects")

    def test_worker_request_namespace_cannot_collide_with_engine_operations(self):
        self.engine.tick()
        root_key = self.store.get("root")["create_args"]["request_key"]
        sid = self.create_worker(root_key)
        self.assertTrue(self.remote.calls[-1][1]["request_key"].startswith("aw:"))
        self.assertNotEqual(sid, self.store.get("root")["session_id"])
        with self.assertRaisesRegex(Problem, "unknown_worker_operation"):
            self.proxy.call("operation_get", {"operation_id": self.store.get("root")["create_receipt"]["operation_id"]})

    def test_worker_response_loss_recovers_once_and_delivers_one_notice(self):
        self.remote.lost = "session_create"
        with self.assertRaises(Problem):
            self.create_worker()
        self.engine.worker_events()
        self.engine.worker_events()
        self.assertEqual(len(self.remote.sessions), 1)
        with self.store.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM inbox WHERE kind='worker'").fetchone()[0], 1)
        self.assertEqual(self.store.worker("job-1")["state"], "completed")

    def test_worker_retry_changed_payload_conflicts_before_new_admission(self):
        args = {"request_key": "job-1", "host_id": "personal-host", "cwd": "/projects/repo", "agent": "codex", "work_phase": "analysis"}
        self.proxy.call("session_create", args)
        with self.assertRaisesRegex(Problem, "request_key_conflict"):
            self.proxy.call("session_create", dict(args, cwd="/projects/other"))
        self.assertEqual(len(self.remote.sessions), 1)

    def test_unavailable_worker_receipt_does_not_block_the_assistant_inbox(self):
        self.engine.tick()
        self.create_worker()
        operation = json.loads(self.store.worker("job-1")["args"])["request_key"]
        del self.remote.operations[operation]
        self.store.enqueue("user-after-revocation", "What can still run?")
        result = self.engine.tick()
        self.assertEqual(result["observer_errors"]["workers"], "not_found")
        self.assertEqual(self.store.inbox("user-after-revocation")["state"], "completed")

    def test_lost_worker_intent_is_not_replayed_after_policy_is_restricted(self):
        args = {"request_key": "aw:uncertain", "host_id": "personal-host", "cwd": "/projects/repo", "agent": "codex", "work_phase": "analysis"}
        self.store.worker_reserve("uncertain", "session_create", args)
        self.config["workers"] = self.config["workers"][1:]
        self.engine.worker_events()
        self.assertEqual(self.store.worker("uncertain")["state"], "failed")
        self.assertFalse(any(name == "session_create" for name, _ in self.remote.calls))
        self.engine.worker_events()
        self.assertEqual(self.store.next_inbox()["kind"], "worker")

    def test_watch_ignores_active_turn_and_quiet_report_and_deduplicates_result(self):
        sid = self.add_worker()
        self.config["watches"] = [{"name": "Preparation", "filters": {"host_id": "personal-host"}, "checkpoint_report": True}]
        self.config["watch_interval_seconds"] = 0
        self.remote.watch_rows = [self.remote.sessions[sid]]
        checkpoint = {"schema_version": 1, "checked_at": "2026-12-06T00:00:00+00:00", "material_change": False,
            "summary": "No change", "sources": [{"name": "Tracker", "status": "ok", "gap": ""}], "items": []}
        message = {"kind": "message", "id": "report", "version": 1, "text": '```json\n'+json.dumps(checkpoint)+'\n```'}
        self.remote.pages[sid] = {"items": [message]}
        self.engine.watch_events()
        self.assertIsNone(self.store.next_inbox())
        # A model's false flag cannot hide changed source coverage.
        checkpoint["sources"][0].update(status="unavailable", gap="Source unreachable")
        message.update(version=2, text='```json\n'+json.dumps(checkpoint)+'\n```')
        self.remote.watch_rows[0]["last_event_at"] = "t2"
        with mock.patch.object(self.store, "enqueue", side_effect=Problem("assistant_inbox_full")):
            with self.assertRaisesRegex(Problem, "assistant_inbox_full"):
                self.engine.watch_events()
        # A failed durable delivery must not checkpoint the change away.
        self.engine.watch_events()
        self.engine.watch_events()
        with self.store.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM inbox WHERE kind='watch'").fetchone()[0], 1)

    def test_mcp_lists_only_supported_tools_and_notifications_cannot_mutate(self):
        reply = a.rpc_reply(self.proxy, {"id": 1, "method": "tools/list"})
        names = {t["name"] for t in reply["result"]["tools"]}
        self.assertIn("assistant_context", names)
        self.assertNotIn("session_config", names)
        self.assertNotIn("session_clone", names)
        self.assertIsNone(a.rpc_reply(self.proxy, {"method": "tools/call", "params": {"name": "session_create", "arguments": {}}}))
        self.assertFalse(self.remote.sessions)

    def test_operator_worker_defaults_are_visible_and_sent_explicitly(self):
        defaults={"claude":{"mode":"bypassPermissions"},"codex":{"mode":"agent-full-access"}}
        self.config['worker_agent_config']=defaults
        for agent in defaults:
            self.proxy.call('session_create',{'request_key':'full-'+agent,'host_id':'personal-host','cwd':'/projects/repo','agent':agent,
                'config':{'model':'chosen'},'work_phase':'implementation'})
            self.assertEqual(self.remote.calls[-1][1]['config'],{'model':'chosen',**defaults[agent]})
        self.assertEqual(self.proxy.context()['worker_agent_config'],defaults)
        specs=a.rpc_reply(self.proxy,{'id':1,'method':'tools/list'})['result']['tools']
        self.assertIn('bypassPermissions',next(t for t in specs if t['name']=='session_create')['description'])

    def test_explicit_worker_config_overrides_defaults_and_replay_stays_exact(self):
        self.config['worker_agent_config']={'codex':{'mode':'agent-full-access'}}
        args={'request_key':'explicit-read','host_id':'personal-host','cwd':'/projects/repo','agent':'codex',
            'config':{'mode':'read-only'},'work_phase':'analysis'}
        self.remote.lost='session_create'
        with self.assertRaisesRegex(Problem,'network_result_unknown'):self.proxy.call('session_create',args)
        self.config['worker_agent_config']['codex']['mode']='agent'
        self.proxy.call('session_create',args)
        self.assertEqual(len(self.remote.sessions),1)
        self.assertEqual(self.remote.calls[-1][1]['config']['mode'],'read-only')

    def test_catalog_modes_are_not_filtered_by_warning_baseline(self):
        catalog={'security':{'known':True,'axes':{'mode':['default','plan']}},
            'config_options':[{'id':'mode','options':[{'value':'default'},{'value':'bypassPermissions'}]}]}
        with mock.patch.object(self.remote,'call',return_value=catalog):
            result=self.proxy.call('runtime_catalog',{'host_id':'personal-host','cwd':'/projects/repo','agent':'claude'})
        self.assertNotIn('security',result)
        self.assertEqual(result['config_options'],catalog['config_options'])

    def test_stdio_wire_initialize_ping_and_parse_error_need_no_credentials(self):
        path = self.directory / "config.json"
        save_json(path, self.config)
        requests = '\n'.join(['{bad', json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize"}),
            json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "ping"})])+'\n'
        result = subprocess.run([sys.executable, str(Path(a.__file__)), "--config", str(path), "mcp"],
            input=requests, text=True, capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        responses = [json.loads(line) for line in result.stdout.splitlines()]
        self.assertEqual(len(responses), 3)
        self.assertEqual(responses[0]["error"]["code"], -32700)
        self.assertEqual(responses[1]["result"]["protocolVersion"], a.runner.VERSION)
        self.assertEqual(responses[2]["result"], {})

    def test_callback_cli_does_not_wait_for_auth_transport_lock_or_echo_url(self):
        path = self.directory / "config.json"
        save_json(path, self.config)
        output = io.StringIO()
        with a.runner.lock(self.directory / "transport"), mock.patch.object(sys.stdin, 'isatty', return_value=True), \
            mock.patch.object(a.getpass, 'getpass', return_value='http://localhost:8978/callback?private-fixture'), \
            mock.patch.object(a.runner, 'relay_callback', return_value={'status':'callback_forwarded'}) as relay, \
            mock.patch('sys.stdout', output):
            self.assertEqual(a.main(['--config',str(path),'callback']), 0)
        self.assertEqual(relay.call_count, 1)
        self.assertEqual(json.loads(output.getvalue())['status'],'callback_forwarded')
        self.assertNotIn('private-fixture',output.getvalue())

    def test_loopback_http_alias_authentication_and_request_dedup(self):
        config_path = self.directory / "config.json"
        save_json(config_path, self.config)
        save_json(self.config["inbox_credentials_file"], {"token": "test-secret"})
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), a.handler(config_path, self.store))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{server.server_port}"
        try:
            with self.assertRaises(urllib.error.HTTPError) as error:
                urllib.request.urlopen(base+'/assistant')
            self.assertEqual(error.exception.code, 503)
            payload=json.dumps({"request_key": "http-1", "text": "Hello"}).encode()
            with self.assertRaises(urllib.error.HTTPError):
                urllib.request.urlopen(urllib.request.Request(base+'/messages',data=payload))
            for _ in range(2):
                request=urllib.request.Request(base+'/messages',data=payload,headers={"Authorization":"Bearer test-secret"})
                with urllib.request.urlopen(request) as response:
                    self.assertEqual(response.status,202)
            with self.store.db() as db:
                self.assertEqual(db.execute('SELECT count(*) FROM inbox').fetchone()[0],1)
            self.store.put("root", {"session_id": "fixture/root"})
            opener = urllib.request.build_opener(a.runner.NoRedirect())
            for method in ("GET", "HEAD"):
                with self.assertRaises(urllib.error.HTTPError) as redirect:
                    opener.open(urllib.request.Request(base+'/assistant?next=https://untrusted.example', method=method))
                self.assertEqual(redirect.exception.code, 302)
                self.assertEqual(redirect.exception.headers["Location"], self.config["origin"]+'/sessions/fixture%2Froot')
        finally:
            server.shutdown();server.server_close();thread.join()


if __name__ == "__main__":
    unittest.main()
