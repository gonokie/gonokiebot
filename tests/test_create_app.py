import json
import re
import threading
import unittest
import urllib.error
import urllib.request

import create_app


class ManifestTests(unittest.TestCase):
    def test_manifest_asks_for_the_documented_permissions_and_no_webhook(self):
        app = create_app.manifest("you-bot", "you/bot", "http://127.0.0.1:9/callback")
        self.assertEqual(app["hook_attributes"]["active"], False)
        self.assertEqual(app["default_permissions"]["contents"], "write")
        self.assertEqual(app["default_permissions"]["vulnerability_alerts"], "read")
        self.assertFalse(app["public"])
        self.assertEqual(app["redirect_url"], "http://127.0.0.1:9/callback")

    def test_form_page_carries_the_manifest_safely(self):
        app = create_app.manifest('a"<b>', "you/bot", "http://x/callback")
        page = create_app.form_page(app, "s1")
        self.assertIn('action="https://github.com/settings/apps/new?state=s1"', page)
        value = re.search(r'name="manifest" value="([^"]*)"', page)[1]
        self.assertNotIn("<", value)
        self.assertIn("organizations/acme/settings/apps/new", create_app.form_page(app, "s1", org="acme"))

    def test_store_never_puts_the_key_on_the_command_line(self):
        calls = []
        create_app.store(
            "you/bot", {"client_id": "Iv1.abc", "pem": "pem-contents-7f3a"}, run=lambda cmd, **kw: calls.append((cmd, kw))
        )
        self.assertEqual(
            calls[0][0], ["gh", "variable", "set", "BOT_CLIENT_ID", "-R", "you/bot", "--body", "Iv1.abc"]
        )
        self.assertEqual(calls[1][0], ["gh", "secret", "set", "BOT_PRIVATE_KEY", "-R", "you/bot"])
        self.assertEqual(calls[1][1]["input"], "pem-contents-7f3a")
        self.assertNotIn("pem-contents-7f3a", json.dumps([cmd for cmd, _ in calls]))


class FlowTests(unittest.TestCase):
    def setUp(self):
        self.flow = create_app.Flow("you-bot", "you/bot")
        self.base = f"http://127.0.0.1:{self.flow.port}"
        self.result = {}
        self.thread = threading.Thread(target=lambda: self.result.update(code=self.flow.wait(timeout=10)))
        self.thread.start()

    def tearDown(self):
        self.flow.done.set()
        self.thread.join(5)

    def get(self, path):
        try:
            with urllib.request.urlopen(self.base + path, timeout=5) as response:
                return response.status, response.read().decode()
        except urllib.error.HTTPError as error:
            return error.code, ""

    def test_serves_the_form_and_accepts_only_its_own_state(self):
        status, page = self.get("/")
        self.assertEqual(status, 200)
        self.assertIn(f"state={self.flow.state}", page)
        self.assertIn(
            f"http://127.0.0.1:{self.flow.port}/callback", page.replace("&quot;", '"').replace("\\/", "/")
        )
        self.assertEqual(self.get("/callback?state=forged&code=evil")[0], 400)
        self.assertEqual(self.get(f"/callback?state={self.flow.state}&code=c0de")[0], 200)
        self.thread.join(5)
        self.assertEqual(self.result["code"], "c0de")


if __name__ == "__main__":
    unittest.main()
