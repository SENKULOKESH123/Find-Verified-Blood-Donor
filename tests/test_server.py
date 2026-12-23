import http.cookiejar
import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path


TEMP_DIR = tempfile.TemporaryDirectory()
os.environ["APP_DB_PATH"] = str(Path(TEMP_DIR.name) / "test.db")

import server  # noqa: E402


class BloodLinkAPITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        server.initialize_db()
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.BloodLinkHandler)
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()
        cls.base_url = f"http://127.0.0.1:{cls.httpd.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.thread.join(timeout=3)
        TEMP_DIR.cleanup()

    def setUp(self):
        self.cookies = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.cookies))

    def request(self, path, method="GET", body=None, opener=None):
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(
            self.base_url + path,
            data=data,
            method=method,
            headers={"Content-Type": "application/json"} if data is not None else {},
        )
        client = opener or self.opener
        try:
            with client.open(request) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read())

    def register(self, email, role="recipient", donor=None, opener=None):
        return self.request(
            "/api/register",
            "POST",
            {
                "name": "Test User",
                "email": email,
                "password": "a-long-test-password",
                "role": role,
                **({"donor": donor} if donor else {}),
            },
            opener=opener,
        )

    def test_registration_login_and_logout(self):
        status, _ = self.register("requester@example.test")
        self.assertEqual(status, 201)
        status, payload = self.request("/api/me")
        self.assertEqual(status, 200)
        self.assertEqual(payload["user"]["email"], "requester@example.test")
        self.assertEqual(self.request("/api/logout", "POST", {})[0], 200)
        self.assertEqual(self.request("/api/me")[0], 401)
        status, _ = self.request(
            "/api/login",
            "POST",
            {"email": "requester@example.test", "password": "a-long-test-password"},
        )
        self.assertEqual(status, 200)

    def test_donor_search_filters_and_never_exposes_phone(self):
        status, _ = self.register(
            "donor@example.test",
            "donor",
            {
                "blood_group": "O+",
                "city": "Chennai",
                "phone": "+15551234567",
                "sms_opt_in": True,
            },
        )
        self.assertEqual(status, 201)
        status, payload = self.request("/api/donors?blood_group=O%2B&city=Chennai")
        self.assertEqual(status, 200)
        self.assertEqual(len(payload["donors"]), 1)
        self.assertEqual(payload["donors"][0]["blood_group"], "O+")
        self.assertNotIn("phone", payload["donors"][0])
        self.assertNotIn("+15551234567", json.dumps(payload))
        anonymous = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())
        )
        self.assertEqual(self.request("/api/donors", opener=anonymous)[0], 401)

    def test_request_creation_tracking_and_owner_isolation(self):
        self.assertEqual(self.register("tracking-requester@example.test")[0], 201)
        donor_opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())
        )
        self.assertEqual(
            self.register(
                "matching-donor@example.test",
                "donor",
                {
                    "blood_group": "O+",
                    "city": "Chennai",
                    "phone": "+15559876543",
                    "sms_opt_in": False,
                },
                opener=donor_opener,
            )[0],
            201,
        )
        status, created = self.request(
            "/api/requests",
            "POST",
            {
                "blood_group": "O+",
                "city": "Chennai",
                "units": 2,
                "urgency": "emergency",
                "notes": "",
            },
        )
        self.assertEqual(status, 201)
        self.assertEqual(created["notifications"]["matched_donors"], 1)
        self.assertEqual(created["notifications"]["not_configured"], 1)
        status, detail = self.request(f"/api/requests/{created['request']['id']}")
        self.assertEqual(status, 200)
        self.assertEqual(detail["request"]["tracking_code"], created["request"]["tracking_code"])
        match_status, matches = self.request("/api/matches", opener=donor_opener)
        self.assertEqual(match_status, 200)
        self.assertIn(created["request"]["id"], [match["id"] for match in matches["matches"]])
        self.assertEqual(
            self.request(
                f"/api/requests/{created['request']['id']}/respond",
                "POST",
                {},
                opener=donor_opener,
            )[0],
            201,
        )
        status, detail = self.request(f"/api/requests/{created['request']['id']}")
        self.assertEqual(status, 200)
        self.assertEqual(detail["responses"][0]["phone"], "+15559876543")
        self.assertEqual(
            self.request(
                f"/api/requests/{created['request']['id']}",
                "PATCH",
                {"status": "fulfilled"},
            )[0],
            200,
        )
        self.assertEqual(
            self.request(
                f"/api/requests/{created['request']['id']}",
                "PATCH",
                {"status": "cancelled"},
            )[0],
            409,
        )
        second = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        self.assertEqual(
            self.request(f"/api/requests/{created['request']['id']}", opener=second)[0],
            401,
        )

    def test_donor_can_update_consent_and_availability(self):
        self.assertEqual(
            self.register(
                "profile@example.test",
                "donor",
                {
                    "blood_group": "A+",
                    "city": "Austin",
                    "phone": "+15557654321",
                    "sms_opt_in": True,
                },
            )[0],
            201,
        )
        status, _ = self.request(
            "/api/donors/me",
            "PATCH",
            {"available": False, "sms_opt_in": False},
        )
        self.assertEqual(status, 200)
        status, profile = self.request("/api/me")
        self.assertEqual(status, 200)
        self.assertFalse(profile["donor"]["available"])
        self.assertFalse(profile["donor"]["sms_opt_in"])
        status, donors = self.request("/api/donors?city=Austin")
        self.assertEqual(status, 200)
        self.assertEqual(donors["donors"], [])

    def test_validation_duplicate_accounts_and_login_errors(self):
        self.assertEqual(self.register("invalid", "recipient")[0], 400)
        self.assertEqual(self.register("bad-role@example.test", ["donor"])[0], 400)
        self.register("dupe@example.test")
        self.assertEqual(self.register("dupe@example.test")[0], 409)
        self.assertEqual(
            self.request(
                "/api/requests",
                "POST",
                {"blood_group": "O+", "city": "Chennai", "urgency": ["urgent"]},
            )[0],
            400,
        )
        self.assertEqual(
            self.request("/api/requests/999", "PATCH", {"status": ["fulfilled"]})[0],
            400,
        )
        self.assertEqual(
            self.request(
                "/api/requests",
                "POST",
                {"blood_group": "not-a-group", "city": "Chennai", "units": 11},
            )[0],
            400,
        )
        self.assertEqual(
            self.request(
                "/api/login",
                "POST",
                {"email": "dupe@example.test", "password": "incorrect-password"},
            )[0],
            401,
        )


if __name__ == "__main__":
    unittest.main()
