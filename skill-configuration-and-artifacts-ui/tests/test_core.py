from scope_requests import file_edit
import http.cookiejar
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import HTTPCookieProcessor, ProxyHandler, Request, build_opener

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "assets" / "runtime"))
sys.path.insert(0, str(ROOT / "examples"))
from skill_ui import UIError
from skill_ui.server import Server
from skill_ui.storage import JsonConfig
from skill_ui.contracts import public_config
from studio_adapter import Studio
from layers_adapter import LayeredStudio

TMP = Path(os.environ.get("SKILL_UI_TEST_TMP", Path.cwd() / "tmp" / "skill-ui-tests")).resolve()
TMP.mkdir(parents=True, exist_ok=True)


class CoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=TMP)
        self.project = Path(self.tmp.name)
        self.servers = []

    def tearDown(self):
        for server, thread in self.servers:
            server.shutdown()
            thread.join(10)
            server.closed.set()
            server.server_close()
        self.tmp.cleanup()

    def server(self, page, adapter_class=Studio, **kwargs):
        server = Server(adapter_class(self.project), self.project, page, self.project, **kwargs)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval":0.05}, daemon=True)
        thread.start()
        self.servers.append((server, thread))
        opener = build_opener(ProxyHandler({}), HTTPCookieProcessor(http.cookiejar.CookieJar()))
        return server, opener

    def request(self, server, opener, path, data=None, headers=None, decode=True):
        base = {"Origin":server.origin, "Content-Type":"application/json", "X-CSRF-Token":server.csrf}
        req = Request(server.origin+path, data=json.dumps(data).encode() if data is not None else None, headers={**base, **(headers or {})})
        try:
            response = opener.open(req, timeout=15)
        except HTTPError as error:
            response = error
        with response:
            raw = response.read()
            return response.status, json.loads(raw) if decode and raw else raw, response.headers

    def login(self, server, opener):
        self.assertEqual(self.request(server,opener,"/api/session",{"token":server.token})[0],200)

    def test_save_receipt_is_idempotent_and_receipt_file_failure_does_not_hide_success(self):
        server, opener = self.server('configuration')
        self.login(server, opener)
        request = {'request_id': 'synthetic_request_123', 'revision': server.adapter.config()['revision'],
                   'changes': file_edit('project', {'format': {'op': 'set', 'value': '纯文本'}})}
        with patch('skill_ui.server.atomic_json', side_effect=OSError('receipt failure')):
            saved = self.request(server, opener, '/api/save', request)[1]
        self.assertEqual(saved['status'], 'saved')
        self.assertFalse(saved['receipt_persisted'])
        with patch.object(server.adapter, 'save', side_effect=AssertionError('must not repeat')):
            self.assertEqual(self.request(server, opener, '/api/save', request)[1], saved)
            self.assertEqual(self.request(server, opener, '/api/save-result', {'request_id': request['request_id']})[1], saved)
        request['changes']['files']['project']['format']['value'] = 'Markdown'
        self.assertEqual(self.request(server, opener, '/api/save', request)[0], 409)

    def test_missing_config_boots_mask_reveal_save_conflict(self):
        server, opener = self.server("configuration")
        self.assertEqual(self.request(server,opener,"/api/state")[0],401)
        self.login(server,opener)
        state = self.request(server,opener,"/api/state")[1]
        self.assertFalse(state["config"]["fields"][0]["effective"]["configured"])
        first = state["config"]["revision"]
        secret = "demo-key-middle-private-987654"
        code, saved, _ = self.request(server,opener,"/api/save",{'revision': first, 'changes': file_edit("project", {"api_key":{"op":"set","value":secret}})})
        self.assertEqual(code,200)
        self.assertNotIn(secret,json.dumps(saved))
        self.assertNotIn("middle-private",json.dumps(saved))
        self.assertNotIn(secret,(self.project/"saved.json").read_text(encoding="utf-8"))
        current = saved["config"]["revision"]
        self.assertEqual(self.request(server,opener,"/api/reveal",{"revision":current,"id":"api_key"})[1]["value"],secret)
        self.assertEqual(self.request(server,opener,"/api/save",{'revision': first, 'changes': file_edit("project", {"format":{"op":"set","value":"纯文本"}})})[1]['config']['field_results']['format']['code'],'conflict')
        self.assertEqual(json.loads((self.project/"demo-state/settings.json").read_text(encoding="utf-8"))["api_key"],secret)
        self.assertEqual(self.request(server,opener,"/api/reveal",{"revision":first,"id":"api_key"})[0],409)

    def test_validation_atomic_unknown_preserved_defaults_and_order(self):
        path=self.project/"config.json"
        path.write_text(json.dumps({"unknown":"keep","key":"existing","ordered":["b","a"]}))
        store=JsonConfig(path,[{"id":"key","label":"Key","sensitive":True,"required":True},
                              {"id":"ordered","label":"顺序","type":"list","default":["c"]},
                              {"id":"enabled","label":"开启","type":"boolean","default":True},
                              {"id":"count","label":"数量","type":"number","depends_on":{"enabled":True}}])
        revision=store.snapshot()["revision"]
        old=path.read_bytes()
        for changes in ({"key":{"op":"unset"}}, {"count":{"op":"set","value":True}},
                        {"enabled":{"op":"set","value":False},"count":{"op":"set","value":3}}):
            with self.assertRaises(UIError):store.save(file_edit("project", changes), revision)
            self.assertEqual(path.read_bytes(),old)
        store.save(file_edit("project", {"ordered":{"op":"set","value":["z","a"]}}), revision)
        self.assertEqual(json.loads(path.read_text()),{"unknown":"keep","key":"existing","ordered":["z","a"]})
        result=store.save(file_edit("project", {"ordered":{"op":"unset"}}), store.snapshot()["revision"])
        self.assertEqual(result["fields"][1]["effective"]["value"],["c"])
        self.assertEqual(result["fields"][1]["effective"]["source"],"default")

    def test_partial_save_keeps_missing_prerequisite_and_rejects_invalid_edits(self):
        server, opener = self.server("configuration")
        self.login(server, opener)
        state = self.request(server, opener, "/api/state")[1]["config"]
        self.assertEqual(state["readiness"], {"ready": False, "missing": ["api_key"]})
        self.assertEqual(state["presentation"]["focus"], ["format", "retain"])
        request = {'revision': state["revision"], 'changes': file_edit("project", {"format": {"op": "set", "value": "纯文本"}})}
        code, preview, _ = self.request(server, opener, "/api/preview", request)
        self.assertEqual(code, 200)
        self.assertEqual(preview["config"]["validation_errors"], [])
        self.assertEqual(preview["config"]["readiness"]["missing"], ["api_key"])
        path = self.project / "demo-state/settings.json"
        self.assertFalse(path.exists())
        code, saved, _ = self.request(server, opener, "/api/save", request)
        self.assertEqual(code, 200)
        self.assertFalse(saved["config"]["readiness"]["ready"])
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"format": "纯文本"})
        request.update(revision=saved["config"]["revision"], changes={"days": {"op": "set", "value": "bad number"}})
        self.assertEqual(self.request(server, opener, "/api/save", request)[0], 422)
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"format": "纯文本"})

    def test_readiness_defaults_dependencies_empty_and_presentation_projection(self):
        store = JsonConfig(self.project / "settings.json", [
            {"id": "count", "label": "Count", "type": "number", "required": True, "default": 0},
            {"id": "enabled", "label": "Enabled", "type": "boolean", "required": True, "default": False},
            {"id": "token", "label": "Token", "sensitive": True, "required": True, "depends_on": {"enabled": True}},
        ])
        state = store.snapshot()
        state["presentation"] = {"title": "Example", "focus": ["count"], "private": "not public"}
        self.assertEqual(public_config(state)["readiness"], {"ready": True, "missing": []})
        self.assertNotIn("private", public_config(state)["presentation"])
        candidate = store.preview(file_edit("project", {"enabled": {"op": "set", "value": True}}), state["revision"])
        self.assertEqual(candidate["readiness"]["missing"], ["token"])
        self.assertTrue(candidate["validation_errors"])
        with self.assertRaises(UIError):
            store.save(file_edit("project", {"enabled": {"op": "set", "value": True}}), state["revision"])
        self.assertFalse(store.path.exists())
        store.path.write_text('{"enabled":true,"token":""}', encoding="utf-8")
        self.assertEqual(public_config(store.snapshot())["readiness"]["missing"], ["token"])

    def test_layer_preview_masking_and_exact_target_save(self):
        server, opener = self.server("configuration", adapter_class=LayeredStudio)
        self.login(server, opener)
        state = self.request(server, opener, "/api/state")[1]["config"]
        request = {'revision': state["revision"], 'changes': file_edit("project_local", {"api_key":{"op":"unset"}})}
        files = {p:p.read_bytes() for p in server.adapter.store.directory.glob("*.json")}
        code, preview, _ = self.request(server, opener, "/api/preview", request)
        self.assertEqual(code, 200)
        key = next(f for f in preview["config"]["fields"] if f["id"] == "api_key")
        self.assertEqual(key["effective"]["source"], "plugin_env")
        self.assertNotIn("value", key["effective"])
        self.assertTrue(all("value" not in row for row in key["rows"]))
        self.assertEqual(files, {p:p.read_bytes() for p in files})
        for target, expected in ((None,"demo-project-key-0002"),("plugin_env","demo-global-key-0001")):
            self.assertEqual(self.request(server, opener, "/api/reveal", {"id":"api_key", "target":target, "revision":state["revision"]})[1]["value"], expected)
        self.assertEqual(self.request(server, opener, "/api/reveal", {"id":"api_key", "target":"../bad", "revision":state["revision"]})[0], 400)
        code, saved, _ = self.request(server, opener, "/api/save", request)
        self.assertEqual(code, 200)
        self.assertEqual(saved["receipt"]["revision"], saved["config"]["revision"])
        self.assertEqual(files[server.adapter.store.path("plugin_env")], server.adapter.store.path("plugin_env").read_bytes())
        self.assertEqual(self.request(server, opener, "/api/preview", request)[1]['config']['field_results']['api_key']['code'], 'conflict')
        self.assertEqual(self.request(server, opener, "/configuration.js", decode=False)[0], 200)

    def test_auth_origin_csrf_and_page_boundaries(self):
        config,cookies=self.server("configuration")
        artifacts,other=self.server("artifacts")
        self.login(artifacts,other)
        self.assertEqual(self.request(config,other,"/api/state")[0],401)
        self.login(config,cookies)
        self.assertEqual(self.request(config,cookies,"/api/residency",{"resident":True})[0],400)
        self.assertEqual(self.request(config,cookies,"/resources/document")[0],404)
        self.assertEqual(self.request(artifacts,other,"/api/reveal",{"id":"api_key"})[0],404)
        self.assertEqual(self.request(config,cookies,"/api/activity",{},headers={"X-CSRF-Token":"wrong"})[0],403)
        self.assertEqual(self.request(config,cookies,"/api/activity",{},headers={"Origin":"https://bad.example"})[0],403)
        self.assertEqual(self.request(config,cookies,"/api/state",headers={"Host":"bad.example"})[0],403)

    def test_independent_lifetime_polling_resident_cancel_and_stop(self):
        config,co=self.server("configuration",idle_seconds=60)
        artifacts,ar=self.server("artifacts",idle_seconds=60)
        self.login(config,co); self.login(artifacts,ar)
        config.last_use-=20; artifacts.last_use-=20
        previous=config.last_use
        self.request(config,co,"/api/state");self.request(config,co,"/api/lifetime")
        self.assertEqual(config.last_use,previous)
        self.request(artifacts,ar,"/api/residency",{"resident":True})
        artifacts.last_use-=1000;config.last_use-=1000
        self.assertTrue(self.request(artifacts,ar,"/api/state")[1]["lifetime"]["resident"])
        self.assertEqual(self.request(config,co,"/api/activity",{})[0],410)
        cancelled=self.request(artifacts,ar,"/api/residency",{"resident":False})[1]
        self.assertFalse(cancelled["resident"]);self.assertEqual(cancelled["remaining"],60)
        self.request(artifacts,ar,"/api/stop",{})
        with self.assertRaises(UIError):artifacts.lifetime()

    def test_download_range_whitelist_and_custom_renderer(self):
        server,opener=self.server("artifacts")
        self.login(server,opener)
        state=self.request(server,opener,"/api/state")[1]
        self.assertEqual(len(state["artifacts"]["items"]),6)
        code,data,headers=self.request(server,opener,"/resources/audio",headers={"Range":"bytes=0-43"},decode=False)
        self.assertEqual(code,206);self.assertEqual(data[:4],b"RIFF");self.assertEqual(len(data),44)
        self.assertEqual(self.request(server,opener,"/resources/audio",headers={"Range":"bytes=999999-"},decode=False)[0],416)
        self.assertEqual(self.request(server,opener,"/resources/%2e%2e%2fsettings.json")[0],404)
        code,data,headers=self.request(server,opener,"/resources/cover?download=1",decode=False)
        self.assertIn("attachment",headers["Content-Disposition"]);self.assertIn("sandbox",headers["Content-Security-Policy"])
        self.assertEqual(self.request(server,opener,"/extensions/receipt-view.js",decode=False)[0],200)
        self.assertEqual(self.request(server,opener,"/extensions/../studio_adapter.py")[0],404)

    def test_vendor_reintegration_and_customizations(self):
        target=self.project/"business/shared/skill_ui"
        command=[sys.executable,str(ROOT/"scripts/vendor.py"),"--target",str(target)]
        first=subprocess.run(command+["--apply","--staging-dir",str(self.project/"tmp")],capture_output=True,text=True)
        self.assertEqual(first.returncode,0,first.stdout+first.stderr)
        original=(target/"server.py").read_bytes()
        # A clean Windows checkout may use CRLF while the manifest hashes LF.
        (target/"server.py").write_bytes(original.replace(b'\r\n', b'\n').replace(b'\n', b'\r\n'))
        current=subprocess.run(command+["--apply"],capture_output=True,text=True)
        self.assertEqual(json.loads(current.stdout)["status"],"current")
        (target/"server.py").write_bytes(original+b"\n# local customization\n")
        conflict=subprocess.run(command+["--apply"],capture_output=True,text=True)
        self.assertEqual(conflict.returncode,2)
        self.assertIn("server.py",json.loads(conflict.stdout)["conflicts"])
        self.assertTrue((target/"server.py").read_bytes().endswith(b"# local customization\n"))

    def test_vendor_refreshes_version_when_runtime_unchanged(self):
        target = self.project / "business/shared/skill_ui"
        command = [sys.executable, str(ROOT / "scripts/vendor.py"), "--target", str(target)]
        apply_command = command + ["--apply", "--staging-dir", str(self.project / "tmp")]
        first = subprocess.run(apply_command, capture_output=True, text=True)
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        manifest_path = target / ".vendor.json"
        expected = json.loads(manifest_path.read_text(encoding="utf-8"))
        runtime = {p.relative_to(target): p.read_bytes() for p in target.rglob("*")
                   if p.is_file() and p != manifest_path}
        manifest_path.write_text(json.dumps({**expected, "version": "0.0.0"}), encoding="utf-8")
        preview = subprocess.run(command, capture_output=True, text=True)
        self.assertEqual(preview.returncode, 0, preview.stdout + preview.stderr)
        self.assertEqual(json.loads(preview.stdout)["status"], "ready")
        self.assertEqual(json.loads(manifest_path.read_text(encoding="utf-8"))["version"], "0.0.0")
        applied = subprocess.run(apply_command, capture_output=True, text=True)
        self.assertEqual(applied.returncode, 0, applied.stdout + applied.stderr)
        self.assertEqual(json.loads(applied.stdout)["status"], "applied")
        self.assertEqual(json.loads(manifest_path.read_text(encoding="utf-8")), expected)
        self.assertEqual(runtime, {p.relative_to(target): p.read_bytes() for p in target.rglob("*")
                                   if p.is_file() and p != manifest_path})

    def test_public_origin_rejects_userinfo_missing_host_invalid_port_and_delimiters(self):
        bad_origins = [
            "http://:secret@example.com",
            "http://@example.com",
            "http://user:pass@example.com",
            "http://:8080",
            "http://example.com:99999",
            "http://example.com:bad",
            "http://example.com?",
            "http://example.com#",
            "http://example.com/path",
        ]
        for origin in bad_origins:
            with self.subTest(origin=origin):
                with self.assertRaises(ValueError):
                    Server(Studio(self.project), self.project, "configuration", self.project, public_origin=origin)


if __name__ == "__main__":unittest.main()
