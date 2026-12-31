import base64
import hashlib
import hmac
import http.cookiejar
import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path


TEMP_DIR = tempfile.TemporaryDirectory()
os.environ["APP_DB_PATH"] = str(Path(TEMP_DIR.name) / "test.db")

import server  # noqa: E402


ADMIN_EMAIL = "admin@example.test"
ADMIN_PASSWORD = "admin-test-password"


class BloodLinkAPITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        server.initialize_db()
        server.ensure_admin(ADMIN_EMAIL, ADMIN_PASSWORD, "Test Administrator")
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
        self.opener = self.fresh_client()

    # -- helpers ---------------------------------------------------------

    def fresh_client(self):
        return urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())
        )

    def request(self, path, method="GET", body=None, opener=None, headers=None):
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(
            self.base_url + path,
            data=data,
            method=method,
            headers={"Content-Type": "application/json"} if data is not None else {},
        )
        for key, value in (headers or {}).items():
            request.add_header(key, value)
        try:
            with (opener or self.opener).open(request) as response:
                raw = response.read()
                return response.status, json.loads(raw) if raw else {}
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read())

    def register_donor(
        self,
        email,
        blood_group="O-",
        city="Chennai",
        phone="+15551234567",
        sms=True,
        ivr=True,
        latitude=None,
        longitude=None,
        opener=None,
    ):
        return self.request(
            "/api/register",
            "POST",
            {
                "name": "Test Donor",
                "email": email,
                "password": "a-long-test-password",
                "blood_group": blood_group,
                "city": city,
                "phone": phone,
                "sms_opt_in": sms,
                "ivr_opt_in": ivr,
                "latitude": latitude,
                "longitude": longitude,
            },
            opener=opener,
        )

    def register_hospital(
        self,
        email,
        license_number,
        city="Chennai",
        latitude=None,
        longitude=None,
        opener=None,
    ):
        return self.request(
            "/api/hospitals/register",
            "POST",
            {
                "name": "Dr Test Contact",
                "email": email,
                "password": "a-long-test-password",
                "institution_name": "Test General Hospital",
                "institution_type": "hospital",
                "license_number": license_number,
                "contact_phone": "+15550001111",
                "address": "1 Test Road",
                "city": city,
                "state": "Tamil Nadu",
                "latitude": latitude,
                "longitude": longitude,
            },
            opener=opener,
        )

    def login_admin(self):
        admin = self.fresh_client()
        status, _ = self.request(
            "/api/login",
            "POST",
            {"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD},
            opener=admin,
        )
        self.assertEqual(status, 200)
        return admin

    def approve(self, hospital_id, admin):
        return self.request(
            f"/api/admin/hospitals/{hospital_id}/verify",
            "PATCH",
            {"decision": "approve", "note": "Credentials checked."},
            opener=admin,
        )

    def create_approved_hospital(self, email, license_number, **kwargs):
        hospital = self.fresh_client()
        self.assertEqual(self.register_hospital(email, license_number, opener=hospital, **kwargs)[0], 201)
        status, profile = self.request("/api/hospitals/me", opener=hospital)
        self.assertEqual(status, 200)
        self.assertEqual(self.approve(profile["hospital"]["id"], self.login_admin())[0], 200)
        return hospital

    # -- accounts --------------------------------------------------------

    def test_donor_registration_login_logout_and_me(self):
        status, payload = self.register_donor("solo-donor@example.test")
        self.assertEqual(status, 201)
        self.assertEqual(payload["user"]["role"], "donor")
        status, me = self.request("/api/me")
        self.assertEqual(status, 200)
        self.assertEqual(me["user"]["email"], "solo-donor@example.test")
        self.assertEqual(me["donor"]["blood_group"], "O-")
        self.assertIsNone(me["hospital"])
        self.assertEqual(self.request("/api/logout", "POST", {})[0], 200)
        self.assertEqual(self.request("/api/me")[0], 401)
        status, _ = self.request(
            "/api/login",
            "POST",
            {"email": "solo-donor@example.test", "password": "a-long-test-password"},
        )
        self.assertEqual(status, 200)

    def test_legacy_recipient_role_is_rejected_with_guidance(self):
        status, payload = self.request(
            "/api/register",
            "POST",
            {
                "name": "Requester",
                "email": "recipient@example.test",
                "password": "a-long-test-password",
                "role": "recipient",
            },
        )
        self.assertEqual(status, 400)
        self.assertIn("/api/hospitals/register", payload["error"])

    def test_registration_donor_alias_endpoint(self):
        status, _ = self.request(
            "/api/donors/register",
            "POST",
            {
                "name": "Alias Donor",
                "email": "alias-donor@example.test",
                "password": "a-long-test-password",
                "blood_group": "A+",
                "city": "Austin",
                "phone": "+15557654321",
            },
        )
        self.assertEqual(status, 201)

    def test_validation_errors_and_duplicate_accounts(self):
        self.assertEqual(self.register_donor("invalid-email")[0], 400)
        self.assertEqual(self.register_donor("bad-group@example.test", blood_group="ZZ")[0], 400)
        self.assertEqual(self.register_donor("bad-phone@example.test", phone="abc")[0], 400)
        self.assertEqual(
            self.request(
                "/api/register",
                "POST",
                {
                    "name": "Short Password",
                    "email": "short-pass@example.test",
                    "password": "short",
                    "blood_group": "O+",
                    "city": "Chennai",
                    "phone": "+15550000009",
                },
            )[0],
            400,
        )
        self.assertEqual(
            self.register_donor("bad-lat@example.test", latitude=200.0)[0], 400
        )
        self.assertEqual(
            self.request(
                "/api/hospitals/register",
                "POST",
                {
                    "name": "Bad Type",
                    "email": "bad-type@example.test",
                    "password": "a-long-test-password",
                    "institution_name": "Clinic",
                    "institution_type": "clinic",
                    "license_number": "LIC-BADTYPE-1",
                    "contact_phone": "+15550001111",
                    "address": "1 Test Road",
                    "city": "Chennai",
                    "state": "Tamil Nadu",
                },
            )[0],
            400,
        )
        self.assertEqual(self.register_donor("dupe-donor@example.test")[0], 201)
        self.assertEqual(self.register_donor("dupe-donor@example.test")[0], 409)
        self.assertEqual(
            self.request(
                "/api/login",
                "POST",
                {"email": "dupe-donor@example.test", "password": "wrong-password"},
            )[0],
            401,
        )

    def test_donor_profile_update_toggles_availability_and_consent(self):
        self.assertEqual(
            self.register_donor("profile@example.test", blood_group="A+", city="Austin")[0], 201
        )
        status, _ = self.request(
            "/api/donors/me",
            "PATCH",
            {"available": False, "sms_opt_in": False, "ivr_opt_in": False, "latitude": 30.27},
        )
        self.assertEqual(status, 200)
        status, profile = self.request("/api/me")
        self.assertEqual(status, 200)
        self.assertFalse(profile["donor"]["available"])
        self.assertFalse(profile["donor"]["sms_opt_in"])
        self.assertFalse(profile["donor"]["ivr_opt_in"])
        self.assertEqual(profile["donor"]["latitude"], 30.27)
        status, donors = self.request("/api/donors?blood_group=A%2B&city=Austin")
        self.assertEqual(status, 200)
        self.assertEqual(donors["donors"], [])

    # -- donor search, compatibility and privacy -------------------------

    def test_search_uses_blood_group_compatibility_and_never_exposes_phone(self):
        self.register_donor("compat-o-neg@example.test", blood_group="O-", city="Compatibility City", phone="+10000000001")
        self.register_donor("compat-a-pos@example.test", blood_group="A+", city="Compatibility City", phone="+10000000002")
        self.register_donor("compat-ab-pos@example.test", blood_group="AB+", city="Compatibility City", phone="+10000000003")

        status, payload = self.request(
            "/api/donors?blood_group=AB%2B&city=Compatibility+City"
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            payload["compatible_donor_groups"],
            ["A-", "AB-", "B-", "O-", "A+", "AB+", "B+", "O+"],
        )
        groups = {donor["blood_group"] for donor in payload["donors"]}
        self.assertEqual(groups, {"O-", "A+", "AB+"})
        self.assertNotIn("+10000000001", json.dumps(payload))
        self.assertNotIn("phone", payload["donors"][0])

        status, payload = self.request(
            "/api/donors?blood_group=O%2B&city=Compatibility+City"
        )
        self.assertEqual(status, 200)
        self.assertEqual(payload["compatible_donor_groups"], ["O-", "O+"])
        self.assertEqual({donor["blood_group"] for donor in payload["donors"]}, {"O-"})

    def test_search_requires_session_and_location(self):
        self.register_donor("searcher@example.test", city="Chennai")
        anonymous = self.fresh_client()
        self.assertEqual(
            self.request("/api/donors?blood_group=O%2B&city=Chennai", opener=anonymous)[0], 401
        )
        self.assertEqual(self.request("/api/donors?blood_group=O%2B")[0], 400)
        self.assertEqual(self.request("/api/donors?city=Chennai", opener=anonymous)[0], 401)
        self.assertEqual(
            self.request("/api/donors?blood_group=O%2B&city=Chennai&latitude=999")[0], 400
        )

    def test_proximity_search_uses_coordinates_within_radius(self):
        # ~3 km from the search point, deliberately in a differently named city.
        self.register_donor(
            "nearby-donor@example.test",
            blood_group="B-",
            city="Elsewhere",
            phone="+10000000004",
            latitude=17.3850,
            longitude=78.4867,
        )
        # ~900 km away: must not match a 25 km search.
        self.register_donor(
            "far-donor@example.test",
            blood_group="B-",
            city="Elsewhere",
            phone="+10000000005",
            latitude=19.0760,
            longitude=72.8777,
        )
        status, payload = self.request(
            "/api/donors?blood_group=B-&latitude=17.4000&longitude=78.5000&radius_km=25"
        )
        self.assertEqual(status, 200)
        self.assertEqual(len(payload["donors"]), 1)
        self.assertEqual(payload["donors"][0]["name"], "Test Donor")
        self.assertLess(payload["donors"][0]["distance_km"], 25)

    def test_haversine_distance(self):
        self.assertAlmostEqual(
            server.haversine_km(17.3850, 78.4867, 17.3850, 78.4867), 0.0, places=6
        )
        distance = server.haversine_km(17.3850, 78.4867, 19.0760, 72.8777)
        self.assertTrue(500 < distance < 700, distance)

    # -- hospital onboarding and admin verification ----------------------

    def test_hospital_registration_is_pending_until_admin_approval(self):
        hospital = self.fresh_client()
        status, payload = self.register_hospital(
            "pending-hospital@example.test", "LIC-PENDING-1", city="Pending City", opener=hospital
        )
        self.assertEqual(status, 201)
        self.assertEqual(payload["hospital"]["status"], "pending")

        status, profile = self.request("/api/hospitals/me", opener=hospital)
        self.assertEqual(status, 200)
        self.assertEqual(profile["hospital"]["status"], "pending")
        hospital_id = profile["hospital"]["id"]

        blocked = self.request(
            "/api/requests",
            "POST",
            {"blood_group": "O+", "city": "Pending City", "units": 1, "urgency": "urgent"},
            opener=hospital,
        )
        self.assertEqual(blocked[0], 403)
        self.assertIn("awaiting administrator verification", blocked[1]["error"])

        # A donor may not approve registrations.
        self.register_donor("not-admin@example.test")
        self.assertEqual(
            self.request("/api/admin/hospitals/pending")[0], 403
        )

        admin = self.login_admin()
        status, pending = self.request("/api/admin/hospitals/pending", opener=admin)
        self.assertEqual(status, 200)
        self.assertIn(hospital_id, [item["id"] for item in pending["hospitals"]])

        self.assertEqual(self.approve(hospital_id, admin)[0], 200)
        self.assertEqual(self.approve(hospital_id, admin)[0], 409)

        status, profile = self.request("/api/hospitals/me", opener=hospital)
        self.assertEqual(profile["hospital"]["status"], "approved")
        self.assertEqual(profile["hospital"]["decision_note"], "Credentials checked.")

        created = self.request(
            "/api/requests",
            "POST",
            {"blood_group": "O+", "city": "Pending City", "units": 1, "urgency": "urgent"},
            opener=hospital,
        )
        self.assertEqual(created[0], 201)

    def test_rejected_hospital_cannot_request_donors(self):
        hospital = self.fresh_client()
        self.assertEqual(
            self.register_hospital("rejected@example.test", "LIC-REJECTED-1", opener=hospital)[0],
            201,
        )
        hospital_id = self.request("/api/hospitals/me", opener=hospital)[1]["hospital"]["id"]
        admin = self.login_admin()
        status, payload = self.request(
            f"/api/admin/hospitals/{hospital_id}/verify",
            "PATCH",
            {"decision": "reject", "note": "License could not be verified."},
            opener=admin,
        )
        self.assertEqual(status, 200)
        self.assertEqual(payload["status"], "rejected")
        blocked = self.request(
            "/api/requests",
            "POST",
            {"blood_group": "O+", "city": "Chennai", "units": 1, "urgency": "urgent"},
            opener=hospital,
        )
        self.assertEqual(blocked[0], 403)
        self.assertIn("rejected", blocked[1]["error"])

    def test_hospital_registration_validation_and_duplicate_license(self):
        self.assertEqual(
            self.register_hospital("bad-license@example.test", "LIC-VALID-1", city="")[0], 400
        )
        self.assertEqual(
            self.register_hospital("licence-dupe@example.test", "LIC-DUPE-1")[0], 201
        )
        second = self.fresh_client()
        self.assertEqual(
            self.register_hospital(
                "licence-dupe-2@example.test", "LIC-DUPE-1", opener=second
            )[1]["error"],
            "A hospital with that license number is already registered.",
        )

    def test_admin_verify_validation(self):
        admin = self.login_admin()
        self.assertEqual(
            self.request(
                "/api/admin/hospitals/999/verify",
                "PATCH",
                {"decision": "approve"},
                opener=admin,
            )[0],
            404,
        )
        self.assertEqual(
            self.request(
                "/api/admin/hospitals/1/verify",
                "PATCH",
                {"decision": "maybe"},
                opener=admin,
            )[0],
            400,
        )

    # -- emergency requests and matching ---------------------------------

    def test_request_creation_reports_compatible_matching(self):
        hospital = self.create_approved_hospital("matching@example.test", "LIC-MATCH-1", city="Match City")
        self.register_donor("match-o-neg@example.test", blood_group="O-", city="Match City")
        self.register_donor("match-a-pos@example.test", blood_group="A+", city="Match City")
        status, created = self.request(
            "/api/requests",
            "POST",
            {
                "blood_group": "AB+",
                "city": "Match City",
                "units": 2,
                "urgency": "emergency",
                "patient_name": "Test Patient",
                "patient_age": 42,
            },
            opener=hospital,
        )
        self.assertEqual(status, 201)
        matching = created["matching"]
        self.assertEqual(matching["matched_donors"], 2)
        self.assertEqual(
            matching["compatible_donor_groups"],
            ["A-", "AB-", "B-", "O-", "A+", "AB+", "B+", "O+"],
        )
        self.assertEqual(matching["sms_ready"], 2)
        self.assertEqual(matching["ivr_ready"], 2)

        status, detail = self.request(
            f"/api/requests/{created['request']['id']}", opener=hospital
        )
        self.assertEqual(status, 200)
        self.assertEqual(detail["request"]["patient_age"], 42)
        self.assertEqual(detail["request"]["tracking_code"], created["request"]["tracking_code"])

        # A donor cannot read the hospital's request.
        self.register_donor("nosy@example.test", city="Match City")
        self.assertEqual(
            self.request(f"/api/requests/{created['request']['id']}")[0], 404
        )

    def test_request_validation(self):
        hospital = self.create_approved_hospital("req-validation@example.test", "LIC-VALID-2")
        self.assertEqual(
            self.request(
                "/api/requests",
                "POST",
                {"blood_group": "not-a-group", "city": "Chennai"},
                opener=hospital,
            )[0],
            400,
        )
        self.assertEqual(
            self.request(
                "/api/requests",
                "POST",
                {"blood_group": "O+", "city": "Chennai", "units": 11},
                opener=hospital,
            )[0],
            400,
        )
        self.assertEqual(
            self.request(
                "/api/requests",
                "POST",
                {"blood_group": "O+", "city": "Chennai", "urgency": ["urgent"]},
                opener=hospital,
            )[0],
            400,
        )
        self.assertEqual(
            self.request(
                "/api/requests",
                "POST",
                {"blood_group": "O+", "city": "Chennai", "latitude": 12.9},
                opener=hospital,
            )[0],
            400,
        )

    def test_request_status_transitions(self):
        hospital = self.create_approved_hospital("status-hospital@example.test", "LIC-STATUS-1")
        created = self.request(
            "/api/requests",
            "POST",
            {"blood_group": "O+", "city": "Chennai", "units": 1, "urgency": "routine"},
            opener=hospital,
        )[1]
        request_id = created["request"]["id"]
        self.assertEqual(
            self.request(
                f"/api/requests/{request_id}", "PATCH", {"status": "fulfilled"}, opener=hospital
            )[0],
            200,
        )
        self.assertEqual(
            self.request(
                f"/api/requests/{request_id}", "PATCH", {"status": "cancelled"}, opener=hospital
            )[0],
            409,
        )
        self.assertEqual(
            self.request(
                f"/api/requests/{request_id}", "PATCH", {"status": "open"}, opener=hospital
            )[0],
            400,
        )

    # -- donor responses -------------------------------------------------

    def test_donor_response_shares_contact_and_marks_request_matched(self):
        hospital = self.create_approved_hospital("respond-hospital@example.test", "LIC-RESPOND-1")
        donor = self.fresh_client()
        self.assertEqual(
            self.register_donor(
                "responder@example.test",
                blood_group="O-",
                city="Respond City",
                phone="+15559876543",
                opener=donor,
            )[0],
            201,
        )
        created = self.request(
            "/api/requests",
            "POST",
            {"blood_group": "A+", "city": "Respond City", "units": 2, "urgency": "urgent"},
            opener=hospital,
        )[1]
        request_id = created["request"]["id"]

        status, matches = self.request("/api/matches", opener=donor)
        self.assertEqual(status, 200)
        self.assertIn(request_id, [match["id"] for match in matches["matches"]])
        self.assertEqual(matches["matches"][0]["institution_name"], "Test General Hospital")

        self.assertEqual(
            self.request(f"/api/requests/{request_id}/respond", "POST", {}, opener=donor)[0], 201
        )
        self.assertEqual(
            self.request(f"/api/requests/{request_id}/respond", "POST", {}, opener=donor)[0], 409
        )
        status, detail = self.request(f"/api/requests/{request_id}", opener=hospital)
        self.assertEqual(status, 200)
        self.assertEqual(detail["request"]["status"], "matched")
        self.assertEqual(detail["responses"][0]["phone"], "+15559876543")
        self.assertEqual(detail["responses"][0]["source"], "portal")

        # The request no longer appears in the donor's match list.
        status, matches = self.request("/api/matches", opener=donor)
        self.assertNotIn(request_id, [match["id"] for match in matches["matches"]])

    def test_incompatible_donor_cannot_respond(self):
        hospital = self.create_approved_hospital("incompatible@example.test", "LIC-INC-1")
        donor = self.fresh_client()
        self.register_donor(
            "ab-pos@example.test", blood_group="AB+", city="Strict City", opener=donor
        )
        request_id = self.request(
            "/api/requests",
            "POST",
            {"blood_group": "O-", "city": "Strict City", "units": 1, "urgency": "urgent"},
            opener=hospital,
        )[1]["request"]["id"]
        status, payload = self.request(
            f"/api/requests/{request_id}/respond", "POST", {}, opener=donor
        )
        self.assertEqual(status, 403)
        self.assertIn("not compatible", payload["error"])

    def test_unavailable_donor_is_not_matched(self):
        hospital = self.create_approved_hospital("unavail@example.test", "LIC-UNAVAIL-1")
        donor = self.fresh_client()
        self.register_donor(
            "paused@example.test", blood_group="O+", city="Paused City", opener=donor
        )
        self.assertEqual(
            self.request("/api/donors/me", "PATCH", {"available": False}, opener=donor)[0], 200
        )
        created = self.request(
            "/api/requests",
            "POST",
            {"blood_group": "O+", "city": "Paused City", "units": 1, "urgency": "urgent"},
            opener=hospital,
        )[1]
        self.assertEqual(created["matching"]["matched_donors"], 0)
        self.assertEqual(self.request("/api/matches", opener=donor)[0], 403)

    # -- alert dispatch ---------------------------------------------------

    def test_alert_dispatch_reports_outcomes_and_skips_duplicates(self):
        hospital = self.create_approved_hospital("alerts@example.test", "LIC-ALERT-1")
        self.register_donor("alerts-opted@example.test", blood_group="O+", city="Alert City")
        self.register_donor(
            "alerts-silent@example.test",
            blood_group="O+",
            city="Alert City",
            sms=False,
            ivr=False,
        )
        request_id = self.request(
            "/api/requests",
            "POST",
            {"blood_group": "O+", "city": "Alert City", "units": 1, "urgency": "emergency"},
            opener=hospital,
        )[1]["request"]["id"]

        status, payload = self.request(
            "/api/alerts/send",
            "POST",
            {"request_id": request_id, "channels": ["sms", "ivr"]},
            opener=hospital,
        )
        self.assertEqual(status, 200)
        self.assertEqual(payload["matched_donors"], 2)
        self.assertEqual(payload["channels"]["sms"]["not_configured"], 1)
        self.assertEqual(payload["channels"]["sms"]["skipped"], 1)
        self.assertEqual(payload["channels"]["ivr"]["not_configured"], 1)
        self.assertEqual(payload["channels"]["ivr"]["skipped"], 1)
        self.assertEqual(len(payload["results"]), 2)

        status, payload = self.request(
            "/api/alerts/send",
            "POST",
            {"request_id": request_id, "channels": ["sms"]},
            opener=hospital,
        )
        self.assertEqual(status, 200)
        self.assertEqual(payload["channels"]["sms"]["skipped"], 2)
        self.assertEqual(payload["channels"]["sms"]["not_configured"], 0)

        status, detail = self.request(f"/api/requests/{request_id}", opener=hospital)
        self.assertEqual(detail["alerts"]["sms"]["not_configured"], 1)
        self.assertEqual(detail["alerts"]["ivr"]["not_configured"], 1)

        self.assertEqual(
            self.request(
                "/api/alerts/send", "POST", {"request_id": request_id, "channels": ["fax"]},
                opener=hospital,
            )[0],
            400,
        )
        other = self.create_approved_hospital("alerts-other@example.test", "LIC-ALERT-2")
        self.assertEqual(
            self.request(
                "/api/alerts/send", "POST", {"request_id": request_id}, opener=other
            )[0],
            403,
        )

    # -- 90-day donation cooldown -----------------------------------------

    def test_cooldown_maths(self):
        today = datetime.now(timezone.utc).date()
        self.assertEqual(server.cooldown_remaining_days(None), 0)
        self.assertEqual(
            server.cooldown_remaining_days((today - timedelta(days=89)).isoformat()), 1
        )
        self.assertEqual(
            server.cooldown_remaining_days((today - timedelta(days=90)).isoformat()), 0
        )
        self.assertEqual(
            server.cooldown_remaining_days((today - timedelta(days=10)).isoformat()), 80
        )

    def test_recent_donor_is_excluded_from_matching_until_cooldown_ends(self):
        today = datetime.now(timezone.utc).date()
        recent = (today - timedelta(days=10)).isoformat()
        donor = self.fresh_client()
        self.assertEqual(
            self.register_donor(
                "cooldown-donor@example.test",
                blood_group="O-",
                city="Cooldown City",
                opener=donor,
            )[0],
            201,
        )
        status, payload = self.request(
            "/api/donors/me", "PATCH", {"last_donation_date": recent}, opener=donor
        )
        self.assertEqual(status, 200)
        status, me = self.request("/api/me", opener=donor)
        self.assertFalse(me["donor"]["eligible"])
        self.assertEqual(me["donor"]["cooldown_remaining_days"], 80)

        hospital = self.create_approved_hospital("cooldown@example.test", "LIC-COOLDOWN-1")
        created = self.request(
            "/api/requests",
            "POST",
            {"blood_group": "A+", "city": "Cooldown City", "units": 1, "urgency": "urgent"},
            opener=hospital,
        )[1]
        self.assertEqual(created["matching"]["matched_donors"], 0)

        status, matches = self.request("/api/matches", opener=donor)
        self.assertEqual(status, 403)
        self.assertIn("cooldown", matches["error"])
        status, payload = self.request(
            f"/api/requests/{created['request']['id']}/respond", "POST", {}, opener=donor
        )
        self.assertEqual(status, 403)
        self.assertIn("cooldown", payload["error"])

        # Once the cooldown has elapsed the donor is matched again.
        self.assertEqual(
            self.request(
                "/api/donors/me",
                "PATCH",
                {"last_donation_date": (today - timedelta(days=120)).isoformat()},
                opener=donor,
            )[0],
            200,
        )
        status, me = self.request("/api/me", opener=donor)
        self.assertTrue(me["donor"]["eligible"])
        self.assertEqual(me["donor"]["cooldown_remaining_days"], 0)
        status, matches = self.request("/api/matches", opener=donor)
        self.assertEqual(status, 200)
        self.assertIn(created["request"]["id"], [m["id"] for m in matches["matches"]])

    def test_donation_date_validation(self):
        self.register_donor("date-validation@example.test", city="Date City")
        self.assertEqual(
            self.request(
                "/api/donors/me", "PATCH", {"last_donation_date": "31-12-2026"}
            )[0],
            400,
        )
        self.assertEqual(
            self.request(
                "/api/donors/me", "PATCH", {"last_donation_date": "2026-02-30"}
            )[0],
            400,
        )
        self.assertEqual(
            self.request(
                "/api/donors/me", "PATCH", {"last_donation_date": ""}
            )[0],
            200,
        )

    # -- blood stock ------------------------------------------------------

    def test_stock_set_adjust_and_read(self):
        hospital = self.create_approved_hospital("stock@example.test", "LIC-STOCK-1")
        status, payload = self.request(
            "/api/hospitals/stock",
            "POST",
            {"stock": {"O+": 5, "A-": 2}},
            opener=hospital,
        )
        self.assertEqual(status, 200)
        self.assertEqual(payload["stock"]["O+"], 5)
        self.assertEqual(payload["stock"]["A-"], 2)
        self.assertEqual(payload["stock"]["AB+"], 0)
        self.assertEqual(payload["total_units"], 7)

        status, payload = self.request(
            "/api/hospitals/stock", "POST", {"adjust": {"O+": -1, "B+": 3}}, opener=hospital
        )
        self.assertEqual(status, 200)
        self.assertEqual(payload["stock"]["O+"], 4)
        self.assertEqual(payload["stock"]["B+"], 3)
        self.assertEqual(payload["total_units"], 9)

        status, payload = self.request("/api/hospitals/stock", opener=hospital)
        self.assertEqual(status, 200)
        self.assertEqual(payload["stock"]["O+"], 4)
        self.assertEqual(payload["institution_name"], "Test General Hospital")

    def test_stock_validation_and_role_guards(self):
        hospital = self.create_approved_hospital("stock-guard@example.test", "LIC-STOCK-2")
        self.assertEqual(
            self.request("/api/hospitals/stock", "POST", {}, opener=hospital)[0], 400
        )
        self.assertEqual(
            self.request(
                "/api/hospitals/stock",
                "POST",
                {"stock": {"O+": 1}, "adjust": {"O+": 1}},
                opener=hospital,
            )[0],
            400,
        )
        self.assertEqual(
            self.request(
                "/api/hospitals/stock", "POST", {"stock": {"ZZ": 1}}, opener=hospital
            )[0],
            400,
        )
        self.assertEqual(
            self.request(
                "/api/hospitals/stock", "POST", {"stock": {"O+": -3}}, opener=hospital
            )[0],
            400,
        )
        self.assertEqual(
            self.request(
                "/api/hospitals/stock", "POST", {"stock": {"O+": True}}, opener=hospital
            )[0],
            400,
        )
        self.assertEqual(
            self.request(
                "/api/hospitals/stock", "POST", {"adjust": {"O+": -5}}, opener=hospital
            )[0],
            409,
        )
        # A donor cannot manage stock.
        self.register_donor("stock-donor@example.test")
        self.assertEqual(self.request("/api/hospitals/stock")[0], 403)
        self.assertEqual(
            self.request("/api/hospitals/stock", "POST", {"stock": {"O+": 1}})[0], 403
        )

    def test_pending_hospital_cannot_read_or_set_stock(self):
        hospital = self.fresh_client()
        self.assertEqual(
            self.register_hospital("stock-pending@example.test", "LIC-STOCK-3", opener=hospital)[0],
            201,
        )
        self.assertEqual(self.request("/api/hospitals/stock", opener=hospital)[0], 403)
        self.assertEqual(
            self.request(
                "/api/hospitals/stock", "POST", {"stock": {"O+": 2}}, opener=hospital
            )[0],
            403,
        )

    def test_confirmed_donor_reserves_one_stock_unit(self):
        hospital = self.create_approved_hospital("stock-reserve@example.test", "LIC-STOCK-4")
        donor = self.fresh_client()
        self.register_donor(
            "stock-reserving-donor@example.test",
            blood_group="O-",
            city="Stock City",
            opener=donor,
        )
        self.assertEqual(
            self.request(
                "/api/hospitals/stock", "POST", {"stock": {"A+": 2}}, opener=hospital
            )[1]["stock"]["A+"],
            2,
        )
        request_id = self.request(
            "/api/requests",
            "POST",
            {"blood_group": "A+", "city": "Stock City", "units": 1, "urgency": "emergency"},
            opener=hospital,
        )[1]["request"]["id"]

        status, payload = self.request(
            f"/api/requests/{request_id}/respond", "POST", {}, opener=donor
        )
        self.assertEqual(status, 201)
        self.assertEqual(payload["stock_reserved"]["blood_group"], "A+")
        self.assertEqual(payload["stock_reserved"]["units_available"], 1)

        status, stock = self.request("/api/hospitals/stock", opener=hospital)
        self.assertEqual(stock["stock"]["A+"], 1)

    def test_stock_never_goes_below_zero_when_reserving(self):
        hospital = self.create_approved_hospital("stock-zero@example.test", "LIC-STOCK-5")
        donor = self.fresh_client()
        self.register_donor(
            "stock-zero-donor@example.test", blood_group="O-", city="Zero City", opener=donor
        )
        self.request("/api/hospitals/stock", "POST", {"stock": {"A+": 0}}, opener=hospital)
        request_id = self.request(
            "/api/requests",
            "POST",
            {"blood_group": "A+", "city": "Zero City", "units": 1, "urgency": "urgent"},
            opener=hospital,
        )[1]["request"]["id"]
        status, payload = self.request(
            f"/api/requests/{request_id}/respond", "POST", {}, opener=donor
        )
        self.assertEqual(status, 201)
        self.assertEqual(payload["stock_reserved"]["units_available"], 0)
        status, stock = self.request("/api/hospitals/stock", opener=hospital)
        self.assertEqual(stock["stock"]["A+"], 0)

    def test_hospital_without_stock_tracking_is_unaffected(self):
        hospital = self.create_approved_hospital("stock-none@example.test", "LIC-STOCK-6")
        donor = self.fresh_client()
        self.register_donor(
            "stock-none-donor@example.test", blood_group="O-", city="NoStock City", opener=donor
        )
        request_id = self.request(
            "/api/requests",
            "POST",
            {"blood_group": "A+", "city": "NoStock City", "units": 1, "urgency": "urgent"},
            opener=hospital,
        )[1]["request"]["id"]
        status, payload = self.request(
            f"/api/requests/{request_id}/respond", "POST", {}, opener=donor
        )
        self.assertEqual(status, 201)
        self.assertNotIn("stock_reserved", payload)

    # -- Twilio IVR webhooks ----------------------------------------------

    def twilio_signature(self, url, params, token):
        payload = url + "".join(f"{key}{params[key]}" for key in sorted(params))
        digest = hmac.new(token.encode(), payload.encode(), hashlib.sha1).digest()
        return base64.b64encode(digest).decode()

    def post_form(self, path, params, headers):
        data = urllib.parse.urlencode(params).encode()
        request = urllib.request.Request(
            path,
            data=data,
            method="POST",
            headers={"Content-Type": "application/x-www-form-urlencoded", **headers},
        )
        try:
            with self.opener.open(request) as response:
                return response.status, response.read().decode()
        except urllib.error.HTTPError as error:
            return error.code, error.read().decode()

    def test_ivr_webhook_prompts_and_records_donor_decision(self):
        hospital = self.create_approved_hospital("ivr@example.test", "LIC-IVR-1")
        donor = self.fresh_client()
        self.register_donor(
            "ivr-donor@example.test", blood_group="O-", city="Ivr City", phone="+15551112222",
            opener=donor,
        )
        donor_id = self.request("/api/me", opener=donor)[1]["user"]["id"]
        request_id = self.request(
            "/api/requests",
            "POST",
            {"blood_group": "A+", "city": "Ivr City", "units": 1, "urgency": "emergency"},
            opener=hospital,
        )[1]["request"]["id"]

        previous = {key: os.environ.get(key) for key in ("TWILIO_AUTH_TOKEN", "PUBLIC_BASE_URL")}
        os.environ["TWILIO_AUTH_TOKEN"] = "test-token"
        os.environ["PUBLIC_BASE_URL"] = self.base_url
        try:
            url = f"{self.base_url}/ivr/voice?request_id={request_id}&donor={donor_id}"
            unsigned = self.post_form(url, {"CallSid": "CA1"}, {"X-Twilio-Signature": "wrong"})
            self.assertEqual(unsigned[0], 403)

            params = {"CallSid": "CA1"}
            # Twilio signs the full URL (query string included) plus the sorted
            # POST parameters, so only the form fields are passed here.
            signature = self.twilio_signature(url, params, "test-token")
            status, body = self.post_form(url, params, {"X-Twilio-Signature": signature})
            self.assertEqual(status, 200)
            self.assertIn("<Gather", body)
            self.assertIn("Press 1", body)
            self.assertIn("/ivr/gather", body)

            gather_url = f"{self.base_url}/ivr/gather?request_id={request_id}&donor={donor_id}"
            gather_params = {"CallSid": "CA1", "Digits": "1"}
            gather_signature = self.twilio_signature(gather_url, gather_params, "test-token")
            status, body = self.post_form(
                gather_url, gather_params, {"X-Twilio-Signature": gather_signature}
            )
            self.assertEqual(status, 200)
            self.assertIn("Thank you", body)

            status, detail = self.request(f"/api/requests/{request_id}", opener=hospital)
            self.assertEqual(detail["request"]["status"], "matched")
            self.assertEqual(detail["responses"][0]["source"], "ivr")
            self.assertEqual(detail["alerts"]["ivr"]["accepted"], 1)

            decline_url = f"{self.base_url}/ivr/gather?request_id={request_id}&donor={donor_id}"
            decline_params = {"CallSid": "CA2", "Digits": "2"}
            decline_signature = self.twilio_signature(decline_url, decline_params, "test-token")
            status, body = self.post_form(
                decline_url, decline_params, {"X-Twilio-Signature": decline_signature}
            )
            self.assertEqual(status, 200)
            self.assertIn("stay private", body)
        finally:
            for key, value in previous.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value

    def test_ivr_webhook_requires_configured_twilio(self):
        previous = os.environ.pop("TWILIO_AUTH_TOKEN", None)
        try:
            status, payload = self.request(
                "/ivr/voice?request_id=1&donor=1",
                "POST",
                {},
                headers={"Content-Type": "application/json"},
            )
            self.assertEqual(status, 503)
        finally:
            if previous is not None:
                os.environ["TWILIO_AUTH_TOKEN"] = previous


if __name__ == "__main__":
    unittest.main()
