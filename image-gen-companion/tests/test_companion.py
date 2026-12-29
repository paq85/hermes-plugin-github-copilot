import base64
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler
from socketserver import TCPServer
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
NAME = "copilot-bridge-image"
PNG_B64 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+ip1sAAAAASUVORK5CYII="
KEY = "fixture-not-a-production-credential"
APPROVAL_FILE = ".copilot-bridge-image-approval.tmp"


class BridgeHandler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def reply(self, body, status=200, **headers):
        self.send_response(status)
        for name, value in headers.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(json.dumps(body).encode())

    def do_GET(self):
        authorized = self.headers.get("Authorization") == f"Bearer {self.server.key}"
        self.server.calls.append(("GET", self.path, authorized, None))
        if authorized and self.server.sessions_redirect:
            self.reply({}, 302, Location=self.server.sessions_redirect)
        else:
            self.reply({"bridge_version": self.server.bridge_version}, 200 if authorized else 401)

    def do_POST(self):
        authorized = self.headers.get("Authorization") == f"Bearer {self.server.key}"
        self.server.raw_request = self.rfile.read(int(self.headers['Content-Length']))
        self.server.calls.append(("POST", self.path, authorized, json.loads(self.server.raw_request)))
        if not authorized:
            self.reply({}, 401)
            return
        self.reply(*self.server.image_reply[:2], **self.server.image_reply[2])


class NativeTool(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = cls.enterClassContext(tempfile.TemporaryDirectory(prefix="hermes-copilot-image-"))
        cls.home = Path(directory)
        cls.pythonpath = os.environ.get("PYTHONPATH", "")
        cls.bridge = TCPServer(("127.0.0.1", 0), BridgeHandler)
        cls.endpoint = f"http://127.0.0.1:{cls.bridge.server_address[1]}/v1"
        cls.addClassCleanup(cls.bridge.server_close)
        thread = threading.Thread(target=cls.bridge.serve_forever, daemon=True)
        thread.start()
        cls.addClassCleanup(thread.join)
        cls.addClassCleanup(cls.bridge.shutdown)
        # Copy the actual model-provider plugin; its probe hits only our authenticated test listener.
        source = Path(os.environ["COPILOT_MODEL_PLUGIN_SOURCE"])
        shutil.copytree(source, cls.home / "plugins" / "copilot-bridge",
                        ignore=shutil.ignore_patterns(".git", "__pycache__"))
        cls.bridge.bridge_version = next(
            line.split('"')[1] for line in (source / "bridge_process.py").read_text().splitlines()
            if line.startswith("BRIDGE_VERSION = "))
        test_tmp = cls.home / "tmp"
        test_tmp.mkdir()
        cls.enterClassContext(patch.dict(os.environ, {
            "HERMES_HOME": directory,
            # Keep gateway import from starting Hermes's detached scratch pruner.
            "TMPDIR": str(test_tmp),
            "HERMES_BUNDLED_PLUGINS": str(cls.home / "empty-bundled-plugins"),
            "HERMES_ENABLE_PROJECT_PLUGINS": "0",
            "HERMES_DISABLE_LAZY_INSTALLS": "1",
            "COPILOT_BRIDGE_BASE_URL": cls.endpoint,
            # Use upstream's real resolver with a synthetic credential, not a fork key file.
            "COPILOT_BRIDGE_API_KEY": KEY,
        }, clear=True))
        companion = cls.home / "plugins" / NAME
        companion.mkdir()
        for filename in ("plugin.yaml", "__init__.py", "consent.py"):
            shutil.copyfile(ROOT / filename, companion / filename)
        (cls.home / "config.yaml").write_text(
            f"plugins:\n  enabled: [{NAME}]\n  disabled: [basic]\n"
            f"image_gen:\n  provider: {NAME}\n", encoding="utf-8")
        proc = cls.approve(cls.home, cls.endpoint)
        if proc.returncode != 0:
            raise AssertionError(proc.stdout + proc.stderr)
        # Exercise the normal model-provider startup before using images in this process.
        # The configured fixture URL is unmanaged, so loading the model plugin never installs anything.
        from providers import get_provider_profile
        profile = get_provider_profile("copilot-bridge")
        if profile is None or profile.base_url != cls.endpoint:
            raise AssertionError("Copilot model provider did not register the fixture endpoint")

    def setUp(self):
        self.bridge.calls = []
        self.bridge.key = KEY
        self.bridge.sessions_redirect = None
        self.bridge.image_reply = ({"data": [{"b64_json": PNG_B64}]}, 200, {})

    def generate(self, **args):
        from tools.image_generation_tool import _handle_image_generate
        return json.loads(_handle_image_generate({"prompt": "Draw a lighthouse", **args}))

    def test_native_tool_posts_prompt_and_saves_image_in_this_profile(self):
        result = self.generate()
        self.assertTrue(result["success"], result)
        self.assertEqual(result["provider"], NAME)
        path = Path(result["image"])
        self.assertEqual(path.parent, self.home / "cache" / "generated" / "images")
        self.assertEqual(path.read_bytes(), base64.b64decode(PNG_B64))
        self.assertEqual(self.bridge.calls, [
            ("GET", "/v1/sessions", True, None),
            ("POST", "/v1/images/generations", True, {"prompt": "Draw a lighthouse"}),
        ])

    @staticmethod
    def approve(home, endpoint):
        command = home / "plugins" / NAME / "consent.py"
        return subprocess.run([sys.executable, str(command), "approve", str(home), endpoint],
                              capture_output=True, text=True, timeout=30)

    def approve_profile(self, home, endpoint):
        before = self.bridge.calls.copy()
        proc = self.approve(home, endpoint)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(self.bridge.calls, before, "approval must not contact the listener")

    def profile_env(self, home):
        return dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home),
                    XDG_CONFIG_HOME=str(self.home / "xdg-config"),
                    HERMES_HOME=str(home), PYTHONPATH=self.pythonpath, PYTHONDONTWRITEBYTECODE="1")

    def run_hermes_python(self, home, script, *args, env=None):
        try:
            proc = subprocess.run([sys.executable, "-c", script, *args],
                                  env=env or self.profile_env(home), capture_output=True, text=True, timeout=60)
        except subprocess.TimeoutExpired as exc:
            self.fail(f"Hermes subprocess timeout: {exc.stdout!r} {exc.stderr!r}")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        return proc.stdout

    def create_fixture_profile(self, name, *, legacy_config=False):
        home = self.home / "profiles" / name
        shutil.copytree(self.home / "plugins", home / "plugins")
        config = f"plugins:\n  enabled: [{NAME}]\n  disabled: [basic]\nimage_gen:\n  provider: {NAME}\n"
        if legacy_config:
            config += f"  copilot_bridge_trusted_endpoint: {self.endpoint}\n"
        (home / "config.yaml").write_text(config, encoding="utf-8")
        return home

    def use_shared_managed_listener(self):
        # Both processes have the managed endpoint and built-in bearer, not a profile-specific key.
        self.bridge.key = "copilot-bridge"
        runtime = self.home / "offline-runtime" / f"v{self.bridge.bridge_version}"
        sdk = runtime / "node_modules" / "@microsoft" / "copilot-sdk"
        sdk.mkdir(parents=True, exist_ok=True)
        (sdk / "package.json").write_text("{}", encoding="utf-8")
        (runtime / "server.mjs").touch()  # No download and no Copilot SDK execution.

    def managed_env(self, home):
        env = self.profile_env(home)
        env.update(COPILOT_BRIDGE_RUNTIME_DIR=str(self.home / "offline-runtime"),
                   COPILOT_BRIDGE_PORT=str(self.bridge.server_address[1]))
        env.pop("COPILOT_BRIDGE_BASE_URL")
        env.pop("COPILOT_BRIDGE_API_KEY")
        env.pop("_HERMES_GATEWAY", None)
        return env

    def dispatch_in_profile(self, home, *, warm_gateway=False):
        return json.loads(self.run_hermes_python(home, """
import json, os, sys
from unittest.mock import patch
from providers import get_provider_profile
from tools.image_generation_tool import _handle_image_generate, check_image_generation_requirements
profile = get_provider_profile("copilot-bridge")
assert profile.base_url == sys.argv[1]
if sys.argv[3] == "gateway":
    os.environ["_HERMES_GATEWAY"] = "1"
resolve = type(profile).resolve_api_key_secret
with patch.object(type(profile), "resolve_api_key_secret", autospec=True, side_effect=resolve) as spy:
    print(json.dumps([check_image_generation_requirements(),
                      json.loads(_handle_image_generate({"prompt": sys.argv[2]})), spy.call_count]))
""", self.endpoint, home.name, "gateway" if warm_gateway else "cli", env=self.managed_env(home)))

    def assert_profile_can_generate(self, home, *, warm_gateway=False):
        available, result, bearer_reads = self.dispatch_in_profile(home, warm_gateway=warm_gateway)
        self.assertTrue(available, result)
        self.assertTrue(result["success"], result)
        self.assertEqual(bearer_reads, 1)
        self.assertEqual(Path(result["image"]).parent, home / "cache/generated/images")
        self.assertEqual(self.bridge.calls, [
            ("GET", "/v1/sessions", True, None),
            ("POST", "/v1/images/generations", True, {"prompt": home.name}),
        ])
        self.bridge.calls.clear()

    def assert_profile_cannot_generate(self, home):
        cached = sorted(home.glob("cache/generated/images/*"))
        available, result, bearer_reads = self.dispatch_in_profile(home)
        self.assertEqual((bearer_reads, self.bridge.calls), (0, []),
                         "an unapproved profile resolved a bearer or contacted the listener")
        self.assertFalse(available, result)
        self.assertEqual(result["error_type"], "bridge_not_trusted", result)
        self.assertEqual(sorted(home.glob("cache/generated/images/*")), cached)

    def test_managed_listener_shared_by_two_profiles_requires_each_profiles_opt_in(self):
        self.use_shared_managed_listener()
        trusted = self.create_fixture_profile("trusted")
        self.approve_profile(trusted, self.endpoint)
        self.assert_profile_can_generate(trusted, warm_gateway=True)
        self.assert_profile_cannot_generate(self.create_fixture_profile("untrusted"))

    def test_cold_gateway_image_dispatch_never_triggers_chat_probe_without_approval(self):
        self.use_shared_managed_listener()
        for name, approval in (("cold-unapproved", None), ("cold-stale", "http://127.0.0.1:1/v1")):
            with self.subTest(name=name):
                self.bridge.calls.clear()
                home = self.create_fixture_profile(name)
                if approval:
                    self.approve_profile(home, approval)
                env = dict(self.managed_env(home), _HERMES_GATEWAY="1")
                result = json.loads(self.run_hermes_python(home, """
import json
from tools.image_generation_tool import _handle_image_generate, check_image_generation_requirements
print(json.dumps([check_image_generation_requirements(),
                  json.loads(_handle_image_generate({"prompt": "do not send"}))]))
""", env=env))
                self.assertEqual(self.bridge.calls, [], "cold image dispatch triggered the chat gate's probe")
                self.assertFalse(result[0], result)
                self.assertEqual(result[1]["error_type"],
                                 "not_configured" if approval else "bridge_not_trusted", result)

    def test_cold_cli_with_stale_approval_does_not_schedule_bridge_install(self):
        home = self.create_fixture_profile("cold-cli-stale")
        self.approve_profile(home, "http://127.0.0.1:1/v1")
        runtime = home / "uninstalled-runtime"
        env = dict(self.managed_env(home), COPILOT_BRIDGE_RUNTIME_DIR=str(runtime))
        for action in ("availability", "dispatch"):
            with self.subTest(action=action):
                result, installs = json.loads(self.run_hermes_python(home, """
import json, sys, threading
from unittest.mock import patch

starts = []
start = threading.Thread.start

def record_start(thread):
    if thread.name == "copilot-bridge-install":
        # Record scheduling synchronously without letting the worker download or run npm.
        starts.append(thread.name)
    else:
        start(thread)

with patch.object(threading.Thread, "start", record_start):
    from tools.image_generation_tool import _handle_image_generate, check_image_generation_requirements
    if sys.argv[1] == "availability":
        result = check_image_generation_requirements()
    else:
        result = json.loads(_handle_image_generate({"prompt": "do not send"}))
print(json.dumps([result, starts]))
""", action, env=env))
                self.assertEqual(installs, [], f"cold CLI {action} scheduled a bridge install")
                self.assertFalse(runtime.exists())
                self.assertEqual(self.bridge.calls, [])
                if action == "availability":
                    self.assertFalse(result)
                else:
                    self.assertFalse(result["success"], result)
                    self.assertIn(result["error_type"], ("not_configured", "bridge_not_trusted"), result)

    def test_hermes_clones_cannot_use_source_profiles_approval(self):
        self.use_shared_managed_listener()
        source = self.create_fixture_profile("clone-source", legacy_config=True)
        self.approve_profile(source, self.endpoint)
        self.assert_profile_can_generate(source)
        for mode in ("config", "all"):
            with self.subTest(mode=mode):
                self.bridge.calls.clear()
                name = "cloned-" + mode
                cloned = Path(self.run_hermes_python(self.home, """
import sys
from hermes_cli.profiles import create_profile
print(create_profile(sys.argv[1], clone_from=sys.argv[2], clone_all=sys.argv[3] == 'all',
                     clone_config=sys.argv[3] == 'config', no_alias=True))
""", name, source.name, mode).splitlines()[-1])
                self.assertEqual(cloned, self.home / "profiles" / name)
                self.assertIn(self.endpoint, (cloned / "config.yaml").read_text(encoding="utf-8"))
                self.assertTrue((cloned / "plugins" / NAME / "plugin.yaml").is_file())
                self.assert_profile_cannot_generate(cloned)
                self.assertFalse((cloned / APPROVAL_FILE).exists())
                self.approve_profile(cloned, self.endpoint)
                self.assert_profile_can_generate(cloned)

    def test_hermes_import_at_original_path_requires_new_approval(self):
        self.use_shared_managed_listener()
        source = self.create_fixture_profile("import-source", legacy_config=True)
        self.approve_profile(source, self.endpoint)
        self.assert_profile_can_generate(source)
        archive = self.home / "offline-profile-export.tar.gz"
        imported = Path(self.run_hermes_python(self.home, """
from pathlib import Path
import sys
from hermes_cli.profiles import export_profile, import_profile
source, archive = map(Path, sys.argv[1:])
export_profile(source.name, str(archive))
source.rename(source.with_name('before-import'))
print(import_profile(str(archive), name=source.name))
""", str(source), str(archive)).splitlines()[-1])
        self.assertEqual(imported, source)
        self.assertIn(self.endpoint, (imported / "config.yaml").read_text(encoding="utf-8"))
        self.assertTrue((imported / "plugins" / NAME / "plugin.yaml").is_file())
        # Export's text redactor can rewrite plugin source. Refresh only the plugin code,
        # leaving the imported config and any profile-root approval state untouched.
        shutil.copytree(self.home / "plugins", imported / "plugins", dirs_exist_ok=True)
        self.assert_profile_cannot_generate(imported)
        self.assertFalse((imported / APPROVAL_FILE).exists())

    def test_copy_to_replaced_profile_directory_cannot_reuse_approval(self):
        self.use_shared_managed_listener()
        source = self.create_fixture_profile("copy-source", legacy_config=True)
        self.approve_profile(source, self.endpoint)
        self.assert_profile_can_generate(source)
        old = source.rename(source.with_name("before-copy"))
        shutil.copytree(old, source)
        self.assertEqual((source / APPROVAL_FILE).read_bytes(), (old / APPROVAL_FILE).read_bytes())
        self.assert_profile_cannot_generate(source)

    def test_only_literal_registered_endpoint_counts_as_consent(self):
        receipt = self.home / APPROVAL_FILE
        original = receipt.read_bytes()
        self.addCleanup(receipt.write_bytes, original)
        for value in ("${COPILOT_BRIDGE_BASE_URL}", self.endpoint + "/", "true", "[", "null",
                      "http://example.test/v1"):
            with self.subTest(value=value):
                self.assertNotEqual(self.approve(self.home, value).returncode, 0)
                self.assertEqual(receipt.read_bytes(), original)
        self.approve_profile(self.home, "http://127.0.0.1:1/v1")
        self.assertEqual(self.generate()["error_type"], "bridge_not_trusted")
        receipt.write_bytes(original + b"\n")
        self.assertEqual(self.generate()["error_type"], "bridge_not_trusted")
        self.assertEqual(self.bridge.calls, [])

    def test_worker_config_snapshot_cannot_supply_profile_consent(self):
        from tools.image_generation_tool import _get_plugin_provider

        provider = _get_plugin_provider(NAME)
        receipt = self.home / APPROVAL_FILE
        self.addCleanup(receipt.write_bytes, receipt.read_bytes())
        receipt.unlink()
        # Hermes may return a frozen, effective worker config even from read_raw_config().
        with patch("hermes_cli.config.read_raw_config", return_value={
            "image_gen": {"copilot_bridge_trusted_endpoint": self.endpoint},
        }):
            self.assertFalse(provider.is_available())
            self.assertEqual(provider.generate("Draw a lighthouse")["error_type"], "bridge_not_trusted")
        self.assertEqual(self.bridge.calls, [])

    def test_posts_literal_utf8_prompt_without_echoing_media_marker(self):
        prompt = "Leuchttürme 🌊 — a sign reading MEDIA: example"
        result = self.generate(prompt=prompt)
        self.assertTrue(result["success"], result)
        self.assertIn(prompt.encode("utf-8"), self.bridge.raw_request)
        self.assertEqual(self.bridge.calls[-1][3], {"prompt": prompt})
        self.assertNotIn("prompt", result)
        self.assertNotIn("MEDIA:", json.dumps(result))

        from gateway.run import _collect_auto_append_media_tags

        messages = [
            {"role": "assistant", "tool_calls": [{"id": "img", "function": {"name": "image_generate"}}]},
            {"role": "tool", "tool_call_id": "img", "content": json.dumps(result)},
        ]
        tags, _ = _collect_auto_append_media_tags(messages)
        self.assertEqual(tags, [f"MEDIA:{result['image']}"])

    def test_edit_upscale_and_blank_prompt_never_contact_bridge(self):
        for args in ({"prompt": " "}, {"image_url": "https://example.test/edit.png"},
                     {"reference_image_urls": ["https://example.test/ref.png"]}, {"upscale": True}):
            with self.subTest(args=args):
                self.assertFalse(self.generate(**args)["success"])
        self.assertEqual(self.bridge.calls, [])

    def test_image_request_allows_bridge_deadline_and_response_grace(self):
        import http.client

        open_connection = http.client.HTTPConnection.connect
        socket_timeouts = []

        def connect(connection):
            if self.bridge.calls:
                socket_timeouts.append(connection.timeout)
            return open_connection(connection)

        with patch.object(http.client.HTTPConnection, "connect", connect):
            result = self.generate()
        self.assertTrue(result["success"], result)
        self.assertEqual(socket_timeouts, [610])

    def test_socket_timeout_is_distinct_from_unavailable_without_retry(self):
        import http.client

        # urllib wraps connection/request timeouts in URLError, but response
        # timeouts can surface as bare TimeoutError. Exercise both entry points.
        original_connect = http.client.HTTPConnection.connect
        original_read = http.client.HTTPResponse.read
        attempts = []

        def connect(connection):
            if self.bridge.calls:  # Leave the authenticated bootstrap alone.
                attempts.append("connect")
                raise TimeoutError(KEY)
            return original_connect(connection)

        def read(response, size=None):
            data = original_read(response, size)
            if size is not None and self.bridge.calls[-1][0] == "POST":
                attempts.append("read")
                raise TimeoutError(KEY)
            return data

        for cls, method, replacement in ((http.client.HTTPConnection, "connect", connect),
                                         (http.client.HTTPResponse, "read", read)):
            with self.subTest(method=method):
                self.bridge.calls.clear()
                attempts.clear()
                with patch.object(cls, method, replacement):
                    result = self.generate()
                self.assertEqual(result["error_type"], "bridge_timeout", result)
                self.assertIn("timed out", result["error"])
                self.assertIn("already", result["error"])
                self.assertNotIn(KEY, json.dumps(result))
                self.assertEqual(len(attempts), 1)

    def test_http_failure_does_not_expose_bridge_body(self):
        self.bridge.image_reply = ({"error": KEY}, 404, {})
        result = self.generate()
        self.assertFalse(result["success"])
        self.assertIn("404", result["error"])
        self.assertIn("Update", result["error"])
        self.assertNotIn(KEY, json.dumps(result))
        self.assertEqual(len([call for call in self.bridge.calls if call[0] == "POST"]), 1)

    def test_http_504_reports_bridge_deadline_without_retry(self):
        self.bridge.image_reply = ({"error": KEY}, 504, {})
        result = self.generate()
        self.assertEqual(result["error_type"], "bridge_http_error", result)
        self.assertIn("HTTP 504", result["error"])
        self.assertIn("deadline", result["error"])
        self.assertNotIn(KEY, json.dumps(result))
        self.assertEqual([call[0] for call in self.bridge.calls], ["GET", "POST"])

    def test_redirect_is_not_followed(self):
        self.bridge.image_reply = ({}, 307, {"Location": "/redirect-target"})
        result = self.generate()
        self.assertEqual(result["error_type"], "bridge_http_error")
        self.assertEqual([call[1] for call in self.bridge.calls], ["/v1/sessions", "/v1/images/generations"])

    def test_bootstrap_redirect_is_not_followed(self):
        self.bridge.sessions_redirect = "/redirect-target"
        result = self.generate()
        self.assertEqual(result["error_type"], "bridge_unavailable")
        self.assertEqual(self.bridge.calls, [("GET", "/v1/sessions", True, None)])

    def test_legacy_client_bootstrap_is_never_used_as_fallback(self):
        from providers import get_provider_profile
        from tools.image_generation_tool import _get_plugin_provider

        profile_cls = type(get_provider_profile("copilot-bridge"))
        with patch.object(profile_cls, "ensure_image_bridge", None), patch.object(
                profile_cls, "create_client") as legacy, patch.object(
                profile_cls, "resolve_api_key_secret") as resolve:
            self.assertFalse(_get_plugin_provider(NAME).is_available())
            self.assertEqual(self.generate()["error_type"], "not_configured")
            legacy.assert_not_called()
            resolve.assert_not_called()
        self.assertEqual(self.bridge.calls, [])

    def test_multiple_images_are_rejected_without_caching(self):
        cached = sorted(self.home.glob("cache/generated/images/*"))
        self.bridge.image_reply = ({"data": [{"b64_json": PNG_B64}, {"b64_json": PNG_B64}]}, 200, {})
        result = self.generate()
        self.assertFalse(result["success"], result)
        self.assertEqual(result.get("error_type"), "invalid_response", result)
        self.assertIsNone(result.get("image"))
        self.assertEqual(sorted(self.home.glob("cache/generated/images/*")), cached)
        self.assertEqual([call[0] for call in self.bridge.calls], ["GET", "POST"])

    def test_invalid_image_is_not_saved(self):
        cached = list(self.home.glob("cache/generated/images/*"))
        self.bridge.image_reply = ({"data": [{"b64_json": PNG_B64 + "!!!!"}]}, 200, {})
        result = self.generate()
        self.assertEqual(result["error_type"], "invalid_response")
        self.assertEqual(list(self.home.glob("cache/generated/images/*")), cached)

    def assert_rejects_image(self, image):
        cached = list(self.home.glob("cache/generated/images/*"))
        self.bridge.image_reply = ({"data": [{"b64_json": base64.b64encode(image).decode("ascii")}]}, 200, {})
        result = self.generate()
        self.assertEqual(result.get("error_type"), "invalid_response", result)
        self.assertEqual(list(self.home.glob("cache/generated/images/*")), cached)

    def test_non_png_is_not_saved(self):
        self.assert_rejects_image(base64.b64decode("UklGRiIAAABXRUJQVlA4IBYAAAAwAQCdASoBAAEADsD+JaQAA3AAAAAA"))

    def test_truncated_png_is_not_saved(self):
        self.assert_rejects_image(base64.b64decode(PNG_B64)[:-1])

    def test_png_with_undecodable_pixels_is_not_saved(self):
        import struct
        import zlib

        png = base64.b64decode(PNG_B64)
        idat = png.index(b"IDAT")
        # Preserve the chunk structure and checksum but replace the pixel stream.
        damaged_payload = b"IDATnot a deflate stream"
        damaged_chunk = (struct.pack(">I", len(damaged_payload) - 4) + damaged_payload
                         + struct.pack(">I", zlib.crc32(damaged_payload)))
        self.assert_rejects_image(png[:idat - 4] + damaged_chunk + png[-12:])

    def test_png_pixel_limit_applies_before_decode(self):
        import io
        import sys
        from PIL import Image
        from tools.image_generation_tool import _get_plugin_provider

        module = sys.modules[type(_get_plugin_provider(NAME)).__module__]
        with io.BytesIO() as data:
            Image.new("RGB", (5, 5)).save(data, "PNG")
            with patch.object(module, "MAX_IMAGE_PIXELS", 24, create=True), patch.object(
                    Image.Image, "load", side_effect=AssertionError("decoded oversized PNG")):
                self.assert_rejects_image(data.getvalue())

    def test_png_byte_limit_applies_before_decode(self):
        import sys
        from tools.image_generation_tool import _get_plugin_provider

        module = sys.modules[type(_get_plugin_provider(NAME)).__module__]
        png = base64.b64decode(PNG_B64)
        with patch.object(module, "MAX_IMAGE_BYTES", len(png) - 1, create=True):
            self.assert_rejects_image(png)

    def test_image_response_byte_limit(self):
        import sys
        from tools.image_generation_tool import _get_plugin_provider

        module = sys.modules[type(_get_plugin_provider(NAME)).__module__]
        with patch.object(module, "MAX_RESPONSE_BYTES", 16):
            self.assert_rejects_image(base64.b64decode(PNG_B64))

    def test_bootstrap_uses_registered_endpoint_after_environment_changes(self):
        from providers import get_provider_profile

        self.assertEqual(get_provider_profile("copilot-bridge").base_url, self.endpoint)
        with patch.dict(os.environ, {
            "COPILOT_BRIDGE_BASE_URL": "https://unused.invalid/v1",
            "http_proxy": "http://proxy.invalid:9", "no_proxy": "",
        }):
            result = self.generate()
        self.assertTrue(result["success"], result)
        self.assertEqual(self.bridge.calls, [
            ("GET", "/v1/sessions", True, None),
            ("POST", "/v1/images/generations", True, {"prompt": "Draw a lighthouse"}),
        ])

    def test_bad_bearer_stops_before_image_request(self):
        with patch.dict(os.environ, {"COPILOT_BRIDGE_API_KEY": "wrong-fixture-key"}):
            result = self.generate()
        self.assertEqual(result["error_type"], "bridge_unavailable", result)
        self.assertEqual(self.bridge.calls, [("GET", "/v1/sessions", False, None)])

    def test_hook_rejects_an_endpoint_other_than_the_registered_one(self):
        from providers import get_provider_profile

        profile = get_provider_profile("copilot-bridge")
        with self.assertRaisesRegex(ValueError, "registered bridge endpoint"):
            profile.ensure_image_bridge(profile.base_url + "/different", api_key=KEY)
        self.assertEqual(self.bridge.calls, [])

    def test_routed_profile_does_not_use_process_bridge_credentials(self):
        from hermes_constants import reset_hermes_home_override, set_hermes_home_override
        from providers import get_provider_profile
        from tools.image_generation_tool import _get_plugin_provider

        provider = _get_plugin_provider(NAME)
        self.assertIsNotNone(provider)
        profile = get_provider_profile("copilot-bridge")
        token = set_hermes_home_override(self.home / "another-profile")
        try:
            self.assertFalse(provider.is_available())
            result = provider.generate("Draw a lighthouse")
            self.assertEqual(result["error_type"], "profile_mismatch")
            with self.assertRaisesRegex(ValueError, "own Hermes process"):
                profile.ensure_image_bridge(profile.base_url, api_key=KEY)
        finally:
            reset_hermes_home_override(token)
        self.assertEqual(self.bridge.calls, [])


if __name__ == "__main__":
    unittest.main()