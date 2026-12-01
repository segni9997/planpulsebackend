"""Tests for sign-in, workspace bootstrap and role administration."""

import io
from datetime import timedelta

from django.core.management import call_command
from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APITestCase

from accounts.models import AuditLog, PermissionRule, Role, RoleAssignment, User, UserSession
from accounts.scoping import has_capability, office_scope, user_subcity_id
from organization.models import Cluster, Office, SubCity


class AccountTestCase(APITestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_demo", stdout=io.StringIO())

    def user(self, username):
        return User.objects.get(username=username)


class AuthTests(AccountTestCase):
    def test_login_returns_a_token_and_the_user_payload(self):
        response = self.client.post(
            "/api/auth/login/", {"username": "hana", "password": "hadaf-demo"}, format="json"
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data["token"])
        self.assertEqual(response.data["user"]["username"], "hana")
        self.assertEqual(response.data["user"]["initials"], "HM")
        self.assertEqual(response.data["user"]["roles"], ["Central coordinator"])

    def test_bad_password_is_rejected(self):
        response = self.client.post(
            "/api/auth/login/", {"username": "hana", "password": "nope"}, format="json"
        )
        self.assertEqual(response.status_code, 400)

    def test_anonymous_requests_are_blocked(self):
        self.assertEqual(self.client.get("/api/bootstrap/").status_code, 401)
        self.assertEqual(self.client.get("/api/actions/").status_code, 401)

    def test_logout_invalidates_the_token(self):
        login = self.client.post(
            "/api/auth/login/", {"username": "abebe", "password": "hadaf-demo"}, format="json"
        )
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {login.data['token']}")
        self.assertEqual(self.client.get("/api/auth/me/").status_code, 200)
        self.assertEqual(self.client.post("/api/auth/logout/").status_code, 200)
        self.assertEqual(self.client.get("/api/auth/me/").status_code, 401)

    def test_login_issues_access_token_and_sets_httponly_refresh_cookie(self):
        response = self.client.post(
            "/api/auth/login/", {"username": "abebe", "password": "hadaf-demo"}, format="json"
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("access_token", response.data)
        self.assertEqual(response.data["expires_in"], 900)  # 15 minutes
        self.assertEqual(response.data["idle_timeout_minutes"], 30)  # Standard user
        self.assertTrue(response.data["session_expires_at"])
        # Check HttpOnly cookie
        cookie = response.cookies.get("planpulse_refresh")
        self.assertIsNotNone(cookie)
        self.assertTrue(cookie["httponly"])
        self.assertEqual(cookie["samesite"], "Lax")

    def test_admin_idle_timeout_is_15_minutes(self):
        # Admin / role management user receives 15 min idle timeout
        response = self.client.post(
            "/api/auth/login/", {"username": "admin", "password": "hadaf-demo"}, format="json"
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["idle_timeout_minutes"], 15)

    def test_bearer_authentication_and_silent_refresh(self):
        login = self.client.post(
            "/api/auth/login/", {"username": "hana", "password": "hadaf-demo"}, format="json"
        )
        token = login.data["access_token"]
        # Authenticate with Bearer
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
        me_resp = self.client.get("/api/auth/me/")
        self.assertEqual(me_resp.status_code, 200)

        # Call silent refresh using the HttpOnly cookie
        refresh_resp = self.client.post("/api/auth/refresh/")
        self.assertEqual(refresh_resp.status_code, 200)
        new_token = refresh_resp.data["access_token"]
        self.assertNotEqual(token, new_token)
        self.assertEqual(refresh_resp.data["expires_in"], 900)

        # New token should be valid
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {new_token}")
        self.assertEqual(self.client.get("/api/auth/me/").status_code, 200)

    def test_absolute_workday_timeout_rejects_refresh(self):
        login = self.client.post(
            "/api/auth/login/", {"username": "hana", "password": "hadaf-demo"}, format="json"
        )
        refresh_cookie = login.cookies.get("planpulse_refresh").value

        # Simulate reaching absolute workday timeout on the session record
        from accounts.models import UserSession
        session = UserSession.objects.get(refresh_token=refresh_cookie)
        session.session_expires_at = timezone.now() - timedelta(minutes=1)
        session.save(update_fields=["session_expires_at"])

        # /api/auth/refresh/ must reject once session_expires_at passes
        refresh_resp = self.client.post("/api/auth/refresh/")
        self.assertEqual(refresh_resp.status_code, 401)
        self.assertEqual(refresh_resp.data.get("code"), "WORKDAY_TIMEOUT_EXPIRED")

        # Session should be marked revoked
        session.refresh_from_db()
        self.assertTrue(session.is_revoked)

    def test_idle_timeout_rejects_refresh_and_revokes_session(self):
        login = self.client.post(
            "/api/auth/login/", {"username": "hana", "password": "hadaf-demo"}, format="json"
        )
        refresh_cookie = login.cookies.get("planpulse_refresh").value
        session = UserSession.objects.get(refresh_token=refresh_cookie)
        session.last_activity_at = timezone.now() - timedelta(minutes=session.idle_timeout_minutes + 1)
        session.save(update_fields=["last_activity_at"])

        response = self.client.post("/api/auth/refresh/")

        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.data.get("code"), "IDLE_TIMEOUT_EXPIRED")
        session.refresh_from_db()
        self.assertTrue(session.is_revoked)
        self.assertEqual(int(response.cookies["planpulse_refresh"]["max-age"]), 0)

    def test_only_user_activity_updates_idle_timestamp(self):
        login = self.client.post(
            "/api/auth/login/", {"username": "hana", "password": "hadaf-demo"}, format="json"
        )
        session = UserSession.objects.get(access_token=login.data["access_token"])
        original_activity = timezone.now() - timedelta(minutes=1)
        session.last_activity_at = original_activity
        session.save(update_fields=["last_activity_at"])
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {session.access_token}")

        self.assertEqual(self.client.get("/api/auth/me/").status_code, 200)
        session.refresh_from_db()
        self.assertEqual(session.last_activity_at, original_activity)

        self.assertEqual(self.client.post("/api/auth/activity/").status_code, 200)
        session.refresh_from_db()
        self.assertGreater(session.last_activity_at, original_activity)

    def test_refresh_does_not_count_as_user_activity(self):
        login = self.client.post(
            "/api/auth/login/", {"username": "hana", "password": "hadaf-demo"}, format="json"
        )
        refresh_cookie = login.cookies.get("planpulse_refresh").value
        session = UserSession.objects.get(refresh_token=refresh_cookie)
        original_activity = timezone.now() - timedelta(minutes=1)
        session.last_activity_at = original_activity
        session.save(update_fields=["last_activity_at"])

        response = self.client.post("/api/auth/refresh/")

        self.assertEqual(response.status_code, 200)
        session.refresh_from_db()
        self.assertEqual(session.last_activity_at, original_activity)


class LoginLockoutTests(AccountTestCase):
    """Wrong passwords are counted, and an allowed role clears the lock."""

    limit = 3

    def setUp(self):
        settings_override = override_settings(LOGIN_MAX_ATTEMPTS=self.limit, LOGIN_LOCK_MINUTES=15)
        settings_override.enable()
        self.addCleanup(settings_override.disable)

    def fail_login(self, username="abebe", password="nope"):
        return self.client.post(
            "/api/auth/login/", {"username": username, "password": password}, format="json"
        )

    def lock_abebe(self):
        for _ in range(self.limit):
            self.fail_login()
        return self.user("abebe")

    def test_every_wrong_password_is_counted_until_the_account_locks(self):
        first = self.fail_login()
        self.assertEqual(first.status_code, 400)
        self.assertEqual(first.data["attempts_left"], self.limit - 1)
        self.assertFalse(first.data["locked"])

        last = None
        for _ in range(self.limit - 1):
            last = self.fail_login()
        self.assertEqual(last.status_code, 423)
        self.assertTrue(last.data["locked"])
        self.assertEqual(last.data["retry_after"], 15)

        user = self.user("abebe")
        self.assertTrue(user.is_locked)
        self.assertEqual(user.failed_attempts, self.limit)

    def test_a_locked_account_refuses_even_the_right_password(self):
        self.lock_abebe()
        response = self.fail_login(password="hadaf-demo")
        self.assertEqual(response.status_code, 423)
        self.assertGreaterEqual(response.data["retry_after"], 1)

    def test_a_successful_login_clears_the_counter(self):
        self.fail_login()
        self.assertEqual(self.user("abebe").failed_attempts, 1)
        response = self.fail_login(password="hadaf-demo")
        self.assertEqual(response.status_code, 200)
        user = self.user("abebe")
        self.assertEqual(user.failed_attempts, 0)
        self.assertIsNone(user.locked_until)

    def test_the_wait_that_has_run_out_starts_a_clean_round(self):
        user = self.user("abebe")
        user.failed_attempts = self.limit
        user.locked_until = timezone.now() - timedelta(minutes=1)
        user.save(update_fields=["failed_attempts", "locked_until"])

        response = self.fail_login(password="hadaf-demo")
        self.assertEqual(response.status_code, 200)
        user.refresh_from_db()
        self.assertEqual(user.failed_attempts, 0)
        self.assertIsNone(user.locked_until)

    def test_a_disabled_account_is_never_counted_into_a_lock(self):
        user = self.user("mekdes")
        user.is_active = False
        user.save(update_fields=["is_active"])

        for _ in range(self.limit + 2):
            self.fail_login("mekdes")
        user.refresh_from_db()
        self.assertEqual(user.failed_attempts, 0)
        self.assertIsNone(user.locked_until)

    def test_the_people_row_carries_the_lock(self):
        target = self.lock_abebe()
        self.client.force_authenticate(self.user("hana"))
        response = self.client.get(f"/api/users/{target.id}/")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data["is_locked"])
        self.assertEqual(response.data["failed_attempts"], self.limit)
        self.assertIsNotNone(response.data["locked_until"])

    def test_a_role_holding_unlock_frees_the_account_at_once(self):
        target = self.lock_abebe()
        self.client.force_authenticate(self.user("hana"))
        response = self.client.post(f"/api/users/{target.id}/unlock/", format="json")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.data["is_locked"])
        self.assertEqual(response.data["failed_attempts"], 0)
        self.assertIsNone(response.data["locked_until"])

        login = self.fail_login(password="hadaf-demo")
        self.assertEqual(login.status_code, 200)

    def test_unlocking_needs_the_permission(self):
        target = self.lock_abebe()
        self.client.force_authenticate(self.user("mekdes"))
        response = self.client.post(f"/api/users/{target.id}/unlock/", format="json")
        self.assertEqual(response.status_code, 403)
        self.assertTrue(self.user("abebe").is_locked)

    def test_the_catalog_lists_unlock_and_the_central_role_holds_it(self):
        self.assertTrue(has_capability(self.user("hana"), "ROLE_PERMISSION", "UNLOCK"))
        self.assertFalse(has_capability(self.user("mekdes"), "ROLE_PERMISSION", "UNLOCK"))

        self.client.force_authenticate(self.user("hana"))
        catalog = {
            resource["resource"]: [action["code"] for action in resource["actions"]]
            for resource in self.client.get("/api/bootstrap/").data["permission_catalog"]
        }
        self.assertIn("UNLOCK", catalog["ROLE_PERMISSION"])


class BootstrapTests(AccountTestCase):
    def test_bootstrap_carries_the_whole_cycle(self):
        self.client.force_authenticate(self.user("hana"))
        response = self.client.get("/api/bootstrap/")
        self.assertEqual(response.status_code, 200)
        data = response.data
        self.assertEqual(data["quarter"]["weeks"], 12)
        self.assertEqual(len(data["weeks"]), 12)
        self.assertEqual(len(data["months"]), 3)
        self.assertEqual(len(data["clusters"]), 4)
        self.assertEqual(len(data["offices"]), 6)
        self.assertEqual(data["tenant"]["name"], "Regional Planning Bureau")
        self.assertEqual(data["read_scope"]["APPROVAL"], "ALL_CLUSTERS")
        self.assertEqual(data["capabilities"]["APPROVAL"]["APPROVE"], "ALL_CLUSTERS")
        self.assertEqual(len(data["permission_catalog"]), len(PermissionRule.RESOURCES))

    def test_bootstrap_is_narrowed_for_a_focal_person(self):
        self.client.force_authenticate(self.user("abebe"))
        data = self.client.get("/api/bootstrap/").data
        self.assertEqual([office["code"] for office in data["offices"]], ["REV"])
        self.assertEqual(len(data["clusters"]), 1)
        self.assertNotIn("APPROVAL", data["capabilities"])
        self.assertIn("WEEKLY_ACTUAL", data["capabilities"])
        self.assertEqual(data["capabilities"]["WEEKLY_ACTUAL"]["SUBMIT"], "OWN_OFFICE")


class ScopeTests(AccountTestCase):
    def test_office_scope_follows_the_role_assignment(self):
        revenue = Office.objects.get(code="REV")
        education = Office.objects.get(code="EDU")

        abebe = office_scope(self.user("abebe"))
        self.assertFalse(abebe.all_access)
        self.assertTrue(abebe.allows(revenue.id))
        self.assertFalse(abebe.allows(education.id))

        # hana is pinned to Bole: her "all clusters" scope stops at the
        # container edge, so a neighbouring sub-city office stays out of reach.
        hana = office_scope(self.user("hana"))
        self.assertFalse(hana.all_access)
        self.assertTrue(hana.allows(revenue.id))
        outside = self.outside_office()
        self.assertFalse(hana.allows(outside.id))

        dawit = office_scope(self.user("dawit"))
        self.assertTrue(dawit.allows(Office.objects.get(code="HLT").id))
        self.assertFalse(dawit.allows(revenue.id))

    def outside_office(self):
        tenant = self.user("hana").tenant
        cluster = Cluster.objects.create(
            tenant=tenant, subcity=SubCity.objects.get(code="YEKA"), name="Yeka probe", color="teal"
        )
        return Office.objects.create(
            tenant=tenant, cluster=cluster, code="YKP", name="Yeka probe office"
        )

    def test_capabilities_are_checked_server_side(self):
        self.assertTrue(has_capability(self.user("hana"), "APPROVAL", "APPROVE"))
        self.assertFalse(has_capability(self.user("abebe"), "APPROVAL", "APPROVE"))
        self.assertTrue(has_capability(self.user("mekdes"), "WEEKLY_ACTUAL", "SUBMIT"))


class RoleAdministrationTests(AccountTestCase):
    def test_focal_person_cannot_read_the_role_registry(self):
        self.client.force_authenticate(self.user("abebe"))
        self.assertEqual(self.client.get("/api/roles/").status_code, 403)

    def test_permission_matrix_can_be_replaced(self):
        self.client.force_authenticate(self.user("hana"))
        role = Role.objects.get(name="Office focal person")
        # Editing needs ownership: the rule under test is the matrix replace, so
        # hand the role to hana the way the API would when she creates one.
        role.created_by = self.user("hana")
        role.save(update_fields=["created_by"])
        payload = {
            "rules": [
                {"resource": "PLAN", "action": "VIEW", "scope": "OWN_OFFICE"},
                {"resource": "WEEKLY_ACTUAL", "action": "SUBMIT", "scope": "OWN_OFFICE"},
            ]
        }
        response = self.client.put(f"/api/roles/{role.id}/permissions/", payload, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["saved"], 2)
        self.assertEqual(role.rules.count(), 2)

        listing = self.client.get("/api/roles/")
        saved = next(item for item in listing.data if item["id"] == role.id)
        self.assertEqual({(rule["action"], rule["scope"]) for rule in saved["rules"]}, {("VIEW", "OWN_OFFICE"), ("SUBMIT", "OWN_OFFICE")})

    def test_weekly_actual_catalog_offers_edit_past_alongside_the_write_actions(self):
        self.client.force_authenticate(self.user("hana"))
        catalog = self.client.get("/api/bootstrap/").data["permission_catalog"]
        weekly = next(item for item in catalog if item["resource"] == "WEEKLY_ACTUAL")
        self.assertEqual(
            [action["code"] for action in weekly["actions"]],
            ["VIEW", "CREATE", "UPDATE", "SUBMIT", "EDIT_PAST"],
        )
        edit_past = weekly["actions"][-1]
        self.assertEqual(edit_past["label"], "Edit past weeks")
        self.assertTrue(edit_past["hint"])

    def test_edit_past_is_saved_and_loaded_on_a_role(self):
        self.client.force_authenticate(self.user("hana"))
        role = Role.objects.get(name="Office focal person")
        role.created_by = self.user("hana")
        role.save(update_fields=["created_by"])
        rules = [
            {"resource": "WEEKLY_ACTUAL", "action": action, "scope": "OWN_OFFICE"}
            for action in ("VIEW", "CREATE", "UPDATE", "SUBMIT", "EDIT_PAST")
        ]
        response = self.client.put(f"/api/roles/{role.id}/permissions/", {"rules": rules}, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["saved"], 5)

        listing = self.client.get("/api/roles/")
        saved = next(item for item in listing.data if item["id"] == role.id)
        self.assertIn(
            {"resource": "WEEKLY_ACTUAL", "action": "EDIT_PAST", "scope": "OWN_OFFICE"},
            saved["rules"],
        )
        self.assertTrue(has_capability(self.user("abebe"), "WEEKLY_ACTUAL", "EDIT_PAST"))

    def test_invalid_rules_are_rejected_without_touching_data(self):
        self.client.force_authenticate(self.user("hana"))
        role = Role.objects.get(name="Office focal person")
        role.created_by = self.user("hana")
        role.save(update_fields=["created_by"])
        before = role.rules.count()
        response = self.client.put(
            f"/api/roles/{role.id}/permissions/",
            {"rules": [{"resource": "PLAN", "action": "FLY", "scope": "OWN_OFFICE"}]},
            format="json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(role.rules.count(), before)

    def test_only_coordinators_can_write_permissions(self):
        self.client.force_authenticate(self.user("dawit"))
        role = Role.objects.get(name="Office focal person")
        response = self.client.put(f"/api/roles/{role.id}/permissions/", {"rules": []}, format="json")
        self.assertEqual(response.status_code, 403)

    def test_assignment_view_lists_the_signed_in_scope(self):
        self.client.force_authenticate(self.user("dawit"))
        response = self.client.get("/api/assignments/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data[0]["role"], "Cluster coordinator")
        self.assertEqual(response.data[0]["clusters"], ["Social Development"])

    def test_create_update_delete_role(self):
        self.client.force_authenticate(self.user("hana"))
        # Create role
        create_res = self.client.post(
            "/api/roles/",
            {
                "name": "Quality Inspector",
                "name_am": "የጥራት ተቆጣጣሪ",
                "initials": "QI",
                "description": "Monitors output and inspection logs",
                "rules": [
                    {"resource": "SUMMARY_REPORT", "action": "VIEW", "scope": "ALL_CLUSTERS"},
                ],
            },
            format="json",
        )
        self.assertEqual(create_res.status_code, 201)
        role_id = create_res.data["id"]
        self.assertEqual(create_res.data["name"], "Quality Inspector")
        self.assertEqual(len(create_res.data["rules"]), 1)

        # Update role
        patch_res = self.client.patch(
            f"/api/roles/{role_id}/",
            {"name": "Lead Quality Inspector", "description": "Senior reviewer"},
            format="json",
        )
        self.assertEqual(patch_res.status_code, 200)
        self.assertEqual(patch_res.data["name"], "Lead Quality Inspector")

        # Delete role
        del_res = self.client.delete(f"/api/roles/{role_id}/")
        self.assertEqual(del_res.status_code, 200)
        self.assertFalse(Role.objects.filter(pk=role_id).exists())

    def test_cannot_delete_role_with_members(self):
        self.client.force_authenticate(self.user("hana"))
        # System role check
        sys_role = Role.objects.get(name="Office focal person")
        sys_role.created_by = self.user("hana")
        sys_role.save(update_fields=["created_by"])
        sys_del = self.client.delete(f"/api/roles/{sys_role.id}/")
        self.assertEqual(sys_del.status_code, 400)
        self.assertIn("System roles cannot be deleted", sys_del.data["detail"])

        # Non-system role with members check
        custom_role = Role.objects.create(
            tenant=self.user("hana").tenant,
            name="Field Auditor",
            is_system=False,
            created_by=self.user("hana"),
        )
        from accounts.models import RoleAssignment
        RoleAssignment.objects.create(
            user=self.user("abebe"),
            role=custom_role,
        )
        del_res = self.client.delete(f"/api/roles/{custom_role.id}/")
        self.assertEqual(del_res.status_code, 400)
        self.assertIn("assigned to it", del_res.data["detail"])

    def test_create_update_delete_user(self):
        self.client.force_authenticate(self.user("hana"))
        office = Office.objects.get(code="REV")
        role = Role.objects.get(name="Office focal person")

        # Create user
        create_res = self.client.post(
            "/api/users/",
            {
                "username": "newplanner",
                "password": "Password123!",
                "name": "New Planner",
                "email": "new@hadaf.gov.et",
                "office_id": office.id,
                "role_id": role.id,
            },
            format="json",
        )
        self.assertEqual(create_res.status_code, 201)
        user_id = create_res.data["id"]
        self.assertEqual(create_res.data["username"], "newplanner")
        self.assertEqual(create_res.data["office_id"], office.id)
        self.assertEqual(len(create_res.data["assignments"]), 1)

        # Verify new user can login
        login_res = self.client.post(
            "/api/auth/login/",
            {"username": "newplanner", "password": "Password123!"},
            format="json",
        )
        self.assertEqual(login_res.status_code, 200)

        # Update user
        self.client.force_authenticate(self.user("hana"))
        patch_res = self.client.patch(
            f"/api/users/{user_id}/",
            {"name": "Updated Planner", "is_active": False},
            format="json",
        )
        self.assertEqual(patch_res.status_code, 200)
        self.assertEqual(patch_res.data["name"], "Updated Planner")
        self.assertFalse(patch_res.data["is_active"])

        # Delete user
        del_res = self.client.delete(f"/api/users/{user_id}/")
        self.assertEqual(del_res.status_code, 200)
        self.assertFalse(User.objects.filter(pk=user_id).exists())


class UserListPaginationTests(AccountTestCase):
    """The People table filters and pages on the server, never in the browser."""

    def test_people_list_pages_and_reports_the_total(self):
        self.client.force_authenticate(self.user("hana"))
        first = self.client.get("/api/users/?limit=2")
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.data["limit"], 2)
        self.assertEqual(first.data["offset"], 0)
        self.assertEqual(len(first.data["results"]), 2)
        # hana is pinned to Bole, so the list holds its four people: the
        # tenant-wide super administrator belongs to no container.
        self.assertGreaterEqual(first.data["count"], 4)

        second = self.client.get("/api/users/?limit=2&offset=2")
        self.assertEqual(second.data["offset"], 2)
        self.assertEqual(second.data["count"], first.data["count"])
        self.assertNotEqual(
            [user["id"] for user in first.data["results"]],
            [user["id"] for user in second.data["results"]],
        )

    def test_without_a_limit_the_whole_tenant_is_returned(self):
        self.client.force_authenticate(self.user("hana"))
        response = self.client.get("/api/users/")
        self.assertEqual(response.data["count"], len(response.data["results"]))
        self.assertEqual(response.data["offset"], 0)
        self.assertEqual(response.data["limit"], response.data["count"])

    def test_search_role_office_and_status_filters_run_on_the_server(self):
        self.client.force_authenticate(self.user("hana"))
        role = Role.objects.get(name="Office focal person")
        education = Office.objects.get(code="EDU")

        searched = self.client.get("/api/users/?search=abebe")
        self.assertEqual([user["username"] for user in searched.data["results"]], ["abebe"])

        by_role = self.client.get(f"/api/users/?role={role.id}&limit=100")
        self.assertTrue(by_role.data["results"])
        for user in by_role.data["results"]:
            self.assertIn(role.id, [assignment["role_id"] for assignment in user["assignments"]])

        by_office = self.client.get(f"/api/users/?office={education.id}")
        self.assertEqual([user["username"] for user in by_office.data["results"]], ["mekdes"])

        inactive = self.client.get("/api/users/?status=INACTIVE")
        self.assertEqual(inactive.data["count"], 0)

    def test_a_focal_person_cannot_read_the_people_list(self):
        self.client.force_authenticate(self.user("abebe"))
        self.assertEqual(self.client.get("/api/users/?limit=10").status_code, 403)


class LanguageAdministrationTests(AccountTestCase):
    """Adding a language is a row plus translations, never a column or a deploy."""

    def admin(self):
        user = self.user("hana")
        user.is_superuser = True
        user.save(update_fields=["is_superuser"])
        return user

    def test_english_amharic_and_oromo_ship_with_the_bootstrap(self):
        self.client.force_authenticate(self.user("hana"))
        response = self.client.get("/api/languages/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual([item["code"] for item in response.data["results"]], ["en", "am", "om"])
        self.assertEqual(response.data["default"], "en")

        bootstrap = self.client.get("/api/bootstrap/").data
        self.assertEqual([item["code"] for item in bootstrap["languages"]], ["en", "am", "om"])
        self.assertEqual(bootstrap["clusters"][0]["translations"]["om"]["name"], "Galii fi Faayinaansii")

    def test_a_new_language_can_be_registered_and_hidden(self):
        self.client.force_authenticate(self.admin())
        created = self.client.post(
            "/api/languages/", {"code": "ti", "name": "Tigrinya", "native": "ትግርኛ"}, format="json"
        )
        self.assertEqual(created.status_code, 201)
        self.assertIn("ti", [item["code"] for item in created.data["results"]])

        hidden = self.client.patch("/api/languages/", {"code": "ti", "is_active": False}, format="json")
        self.assertEqual(hidden.status_code, 200)
        entry = next(item for item in hidden.data["results"] if item["code"] == "ti")
        self.assertFalse(entry["is_active"])

    def test_translation_saves_and_reaches_the_bootstrap_payload(self):
        self.client.force_authenticate(self.admin())
        cluster = self.client.get("/api/bootstrap/").data["clusters"][0]
        saved = self.client.post(
            "/api/translations/",
            {
                "entity": "cluster",
                "object_id": cluster["id"],
                "field": "name",
                "language": "om",
                "text": "Galii fi Faayinaansii Haaraa",
            },
            format="json",
        )
        self.assertEqual(saved.status_code, 200)
        bootstrap = self.client.get("/api/bootstrap/").data
        refreshed = next(item for item in bootstrap["clusters"] if item["id"] == cluster["id"])
        self.assertEqual(refreshed["translations"]["om"]["name"], "Galii fi Faayinaansii Haaraa")

    def test_a_focal_person_cannot_edit_the_language_registry(self):
        self.client.force_authenticate(self.user("abebe"))
        response = self.client.post(
            "/api/languages/", {"code": "so", "name": "Somali"}, format="json"
        )
        self.assertEqual(response.status_code, 403)


class AuditDetailTests(AccountTestCase):
    """Create, edit and delete each keep enough detail to explain themselves.

    The audit screen renders `before`/`after` field by field, so these payloads
    are part of the contract: names instead of ids, plain booleans, and a row
    only when something actually moved.
    """

    def setUp(self):
        self.client.force_authenticate(self.user("hana"))

    def last(self, action, resource="ROLE_PERMISSION"):
        entry = (
            AuditLog.objects.filter(action=action, resource=resource).order_by("-id").first()
        )
        self.assertIsNotNone(entry, f"no {action} row was recorded")
        return entry

    def new_role(self):
        response = self.client.post(
            "/api/roles/",
            {
                "name": "Field Auditor",
                "name_am": "የመስክ ኦዲተር",
                "initials": "FA",
                "description": "Walks the offices",
                "rules": [{"resource": "PLAN", "action": "VIEW", "scope": "ALL_CLUSTERS"}],
            },
            format="json",
        )
        self.assertEqual(response.status_code, 201)
        return response.data

    def test_a_new_role_is_filed_with_its_full_snapshot(self):
        created = self.new_role()

        entry = self.last("CREATE")
        self.assertEqual(entry.payload["kind"], "role")
        self.assertEqual(entry.payload["after"]["name"], "Field Auditor")
        self.assertEqual(entry.payload["after"]["initials"], "FA")
        self.assertEqual(entry.payload["after"]["description"], "Walks the offices")
        self.assertEqual(entry.payload["after"]["rules"], 1)
        self.assertEqual(entry.entity_id, str(created["id"]))

    def test_a_role_edit_keeps_the_old_value_beside_the_new_one(self):
        created = self.new_role()

        response = self.client.patch(
            f"/api/roles/{created['id']}/",
            {"name": "Lead Auditor", "description": "Senior reviewer"},
            format="json",
        )
        self.assertEqual(response.status_code, 200)

        entry = self.last("UPDATE")
        self.assertEqual(entry.payload["before"]["name"], "Field Auditor")
        self.assertEqual(entry.payload["after"]["name"], "Lead Auditor")
        self.assertEqual(entry.payload["before"]["description"], "Walks the offices")
        self.assertEqual(entry.payload["after"]["description"], "Senior reviewer")

    def test_a_save_that_changes_nothing_writes_no_row(self):
        role = self.new_role()
        before = AuditLog.objects.count()

        response = self.client.patch(
            f"/api/roles/{role['id']}/", {"name": role["name"]}, format="json"
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(AuditLog.objects.count(), before)

    def test_a_deleted_role_keeps_what_it_looked_like(self):
        created = self.new_role()

        response = self.client.delete(f"/api/roles/{created['id']}/")
        self.assertEqual(response.status_code, 200)

        entry = self.last("DELETE")
        self.assertEqual(entry.payload["before"]["name"], "Field Auditor")
        self.assertEqual(entry.payload["before"]["rules"], 1)
        self.assertEqual(entry.payload["before"]["members"], 0)
        self.assertNotIn("after", entry.payload)

    def test_a_new_user_records_office_and_access_by_name(self):
        office = Office.objects.get(code="REV")
        role = Role.objects.get(name="Office focal person")
        response = self.client.post(
            "/api/users/",
            {
                "username": "auditor",
                "password": "Password123!",
                "name": "Audit One",
                "email": "auditor@hadaf.gov.et",
                "office_id": office.id,
                "role_id": role.id,
            },
            format="json",
        )
        self.assertEqual(response.status_code, 201)

        entry = self.last("CREATE")
        after = entry.payload["after"]
        self.assertEqual(entry.payload["kind"], "user")
        self.assertEqual(after["username"], "auditor")
        self.assertEqual(after["office"], office.name)
        self.assertTrue(after["active"])
        self.assertEqual(len(after["access"]), 1)
        self.assertIn(role.name, after["access"][0])
        # The password itself is never written down, not even the hash.
        self.assertNotIn("Password123!", str(entry.payload))

    def test_a_user_edit_flags_a_password_change_without_keeping_it(self):
        office = Office.objects.get(code="REV")
        role = Role.objects.get(name="Office focal person")
        created = self.client.post(
            "/api/users/",
            {
                "username": "auditor",
                "password": "Password123!",
                "name": "Audit One",
                "office_id": office.id,
                "role_id": role.id,
            },
            format="json",
        ).data

        response = self.client.patch(
            f"/api/users/{created['id']}/",
            {"name": "Audit Renamed", "is_active": False, "password": "Password456!"},
            format="json",
        )
        self.assertEqual(response.status_code, 200)

        entry = self.last("UPDATE")
        self.assertTrue(entry.payload["password_changed"])
        self.assertEqual(entry.payload["before"]["name"], "Audit One")
        self.assertEqual(entry.payload["after"]["name"], "Audit Renamed")
        self.assertFalse(entry.payload["after"]["active"])
        self.assertNotIn("Password456!", str(entry.payload))

    def test_assignments_show_the_line_that_moved(self):
        user = self.user("abebe")
        current = self.client.get(f"/api/users/{user.id}/").data["assignments"]
        rows = [
            {
                "role_id": row["role_id"],
                "office_id": row["office_id"],
                "cluster_ids": row["cluster_ids"],
            }
            for row in current
        ]
        self.assertTrue(rows, "the demo focal person should already hold one assignment")

        # Re-saving the same rows is not a change, so it leaves no row behind.
        quiet = AuditLog.objects.filter(action="ASSIGN").count()
        self.client.put(
            f"/api/users/{user.id}/assignments/", {"assignments": rows}, format="json"
        )
        self.assertEqual(AuditLog.objects.filter(action="ASSIGN").count(), quiet)

        response = self.client.put(
            f"/api/users/{user.id}/assignments/", {"assignments": []}, format="json"
        )
        self.assertEqual(response.status_code, 200)

        entry = self.last("ASSIGN")
        self.assertEqual(entry.payload["kind"], "user")
        self.assertEqual(entry.payload["before"]["access"], sorted(entry.payload["before"]["access"]))
        self.assertTrue(entry.payload["before"]["access"])
        self.assertEqual(entry.payload["after"]["access"], [])

    def test_a_language_edit_records_the_old_state(self):
        admin = self.user("hana")
        admin.is_superuser = True
        admin.save(update_fields=["is_superuser"])
        self.client.force_authenticate(admin)
        self.client.post(
            "/api/languages/", {"code": "ti", "name": "Tigrinya", "native": "ትግርኛ"}, format="json"
        )

        response = self.client.patch("/api/languages/", {"code": "ti", "is_active": False}, format="json")
        self.assertEqual(response.status_code, 200)

        entry = self.last("UPDATE")
        self.assertEqual(entry.payload["kind"], "language")
        self.assertTrue(entry.payload["before"]["active"])
        self.assertFalse(entry.payload["after"]["active"])

    def test_a_translation_keeps_the_previous_text(self):
        admin = self.user("hana")
        admin.is_superuser = True
        admin.save(update_fields=["is_superuser"])
        self.client.force_authenticate(admin)
        cluster = self.client.get("/api/bootstrap/").data["clusters"][0]

        def save(text):
            return self.client.post(
                "/api/translations/",
                {
                    "entity": "cluster",
                    "object_id": cluster["id"],
                    "field": "name",
                    "language": "om",
                    "text": text,
                },
                format="json",
            )

        save("Galii fi Faayinaansii Haaraa")
        self.assertEqual(save("Galii fi Faayinaansii").status_code, 200)

        entry = self.last("UPDATE")
        self.assertEqual(entry.payload["kind"], "translation")
        self.assertEqual(entry.payload["language"], "om")
        self.assertEqual(entry.payload["after"]["text"], "Galii fi Faayinaansii")
        self.assertEqual(entry.payload["before"]["text"], "Galii fi Faayinaansii Haaraa")


class SubCityBoundaryTests(AccountTestCase):
    """A sub-city is the container: a pinned account never writes outside it."""

    def test_a_pinned_account_only_sees_its_own_container(self):
        self.client.force_authenticate(self.user("hana"))
        data = self.client.get("/api/subcities/").data
        self.assertEqual([row["code"] for row in data["results"]], ["BOLE"])

    def test_a_pinned_account_creates_clusters_inside_its_container(self):
        self.client.force_authenticate(self.user("hana"))
        response = self.client.post("/api/clusters/", {"name": "Pinned probe"}, format="json")
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data["subcity"], "Bole Sub-City")
        self.assertEqual(Cluster.objects.get(name="Pinned probe").subcity.code, "BOLE")

    def test_a_new_cluster_is_listed_before_its_first_office(self):
        # A cluster is only a shell until its first office exists, so the list
        # cannot be derived from offices: the creator must see it straight away.
        self.client.force_authenticate(self.user("hana"))
        created = self.client.post("/api/clusters/", {"name": "Empty probe"}, format="json")
        self.assertEqual(created.status_code, 201)
        listed = [row["id"] for row in self.client.get("/api/clusters/").data["results"]]
        self.assertIn(created.data["id"], listed)
        bootstrap = self.client.get("/api/bootstrap/").data
        self.assertIn(created.data["id"], [row["id"] for row in bootstrap["clusters"]])

    def test_a_container_without_offices_still_lists_its_clusters(self):
        tenant = self.user("hana").tenant
        subcity = SubCity.objects.create(tenant=tenant, code="LMK", name="Lemikura Sub-City")
        probe = Cluster.objects.create(tenant=tenant, subcity=subcity, name="Ayat")
        newcomer = User.objects.create_user(
            username="ela", password="probe-pass", tenant=tenant, subcity=subcity
        )
        RoleAssignment.objects.create(user=newcomer, role=Role.objects.get(name="Central coordinator"))
        self.client.force_authenticate(newcomer)
        listed = self.client.get("/api/clusters/").data["results"]
        self.assertEqual([row["id"] for row in listed], [probe.id])

    def test_a_pinned_account_cannot_plant_a_cluster_in_another_container(self):
        yeka = SubCity.objects.get(code="YEKA")
        self.client.force_authenticate(self.user("hana"))
        response = self.client.post(
            "/api/clusters/", {"name": "Cross container probe", "subcity_id": yeka.id}, format="json"
        )
        self.assertEqual(response.status_code, 403)
        self.assertFalse(Cluster.objects.filter(name="Cross container probe").exists())

    def test_a_pinned_account_places_people_in_its_container(self):
        self.client.force_authenticate(self.user("hana"))
        response = self.client.post(
            "/api/users/", {"username": "bole-probe", "password": "probe-pass"}, format="json"
        )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data["subcity"], "Bole Sub-City")

    def test_a_pinned_account_cannot_place_people_outside_its_container(self):
        yeka = SubCity.objects.get(code="YEKA")
        self.client.force_authenticate(self.user("hana"))
        response = self.client.post(
            "/api/users/",
            {"username": "yeka-probe", "password": "probe-pass", "subcity_id": yeka.id},
            format="json",
        )
        self.assertEqual(response.status_code, 403)
        self.assertFalse(User.objects.filter(username="yeka-probe").exists())

    def test_a_pinned_account_cannot_hand_out_another_containers_cluster(self):
        tenant = self.user("hana").tenant
        probe = Cluster.objects.create(
            tenant=tenant, subcity=SubCity.objects.get(code="YEKA"), name="Yeka probe", color="teal"
        )
        self.client.force_authenticate(self.user("hana"))
        response = self.client.put(
            f"/api/users/{self.user('dawit').id}/assignments/",
            {
                "assignments": [
                    {
                        "role_id": Role.objects.get(name="Cluster coordinator").id,
                        "office_id": None,
                        "cluster_ids": [probe.id],
                    }
                ]
            },
            format="json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertFalse(RoleAssignment.objects.filter(clusters=probe).exists())

    def test_a_pinned_account_can_still_rename_its_own_container(self):
        bole = SubCity.objects.get(code="BOLE")
        self.client.force_authenticate(self.user("hana"))
        response = self.client.patch(
            f"/api/subcities/{bole.id}/", {"name_am": "ቦሌ ክፍለ ከተማ"}, format="json"
        )
        self.assertEqual(response.status_code, 200)

    def test_a_pinned_account_cannot_rename_another_container(self):
        yeka = SubCity.objects.get(code="YEKA")
        self.client.force_authenticate(self.user("hana"))
        response = self.client.patch(
            f"/api/subcities/{yeka.id}/", {"name": "Hijacked"}, format="json"
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(SubCity.objects.get(pk=yeka.id).name, "Yeka Sub-City")

    def test_onboarding_a_sub_city_needs_the_tenant_wide_permission(self):
        self.client.force_authenticate(self.user("hana"))
        response = self.client.post("/api/subcities/", {"name": "Probe Sub-City"}, format="json")
        self.assertEqual(response.status_code, 403)
        self.assertFalse(SubCity.objects.filter(name="Probe Sub-City").exists())

    def test_manage_all_subcities_lifts_the_pin(self):
        hana = self.user("hana")
        PermissionRule.objects.create(
            role=hana.role_assignments.first().role,
            resource="SUBCITY",
            action="MANAGE_ALL",
            scope="ALL_CLUSTERS",
        )
        self.assertIsNone(user_subcity_id(hana))

        self.client.force_authenticate(hana)
        self.assertEqual(self.client.get("/api/subcities/").data["count"], 3)
        created = self.client.post("/api/subcities/", {"name": "Probe Sub-City"}, format="json")
        self.assertEqual(created.status_code, 201)
        self.assertTrue(SubCity.objects.filter(name="Probe Sub-City").exists())

    def test_the_catalog_offers_the_tenant_wide_sub_city_switch(self):
        self.client.force_authenticate(self.user("hana"))
        catalog = self.client.get("/api/bootstrap/").data["permission_catalog"]
        subcity = next(item for item in catalog if item["resource"] == "SUBCITY")
        self.assertEqual([action["code"] for action in subcity["actions"]], ["MANAGE_ALL"])
        self.assertTrue(subcity["actions"][0]["hint"])


class RoleOwnershipTests(AccountTestCase):
    """A role belongs to its author, and never to the account that holds it."""

    def test_a_coordinator_cannot_rewrite_a_role_somebody_else_created(self):
        self.client.force_authenticate(self.user("hana"))
        role = Role.objects.get(name="Office focal person")
        before = sorted(role.rules.values_list("resource", "action", "scope"))

        response = self.client.put(f"/api/roles/{role.id}/permissions/", {"rules": []}, format="json")
        self.assertEqual(response.status_code, 403)
        self.assertIn("roles you created", response.data["detail"])
        self.assertEqual(sorted(role.rules.values_list("resource", "action", "scope")), before)

        renamed = self.client.patch(f"/api/roles/{role.id}/", {"name": "Hijacked"}, format="json")
        self.assertEqual(renamed.status_code, 403)
        self.assertEqual(Role.objects.get(pk=role.id).name, "Office focal person")

    def test_the_role_you_hold_cannot_be_edited_even_by_its_author(self):
        hana = self.user("hana")
        role = Role.objects.get(name="Central coordinator")
        role.created_by = hana
        role.save(update_fields=["created_by"])

        self.client.force_authenticate(hana)
        response = self.client.put(f"/api/roles/{role.id}/permissions/", {"rules": []}, format="json")
        self.assertEqual(response.status_code, 403)
        self.assertIn("role assigned to you", response.data["detail"])
        self.assertTrue(role.rules.exists())

    def test_an_author_can_edit_a_role_nobody_holds(self):
        self.client.force_authenticate(self.user("hana"))
        created = self.client.post("/api/roles/", {"name": "Inspector probe", "rules": []}, format="json")
        self.assertEqual(created.status_code, 201)
        self.assertTrue(created.data["may_manage"])
        self.assertEqual(created.data["created_by"]["username"], "hana")

        saved = self.client.put(
            f"/api/roles/{created.data['id']}/permissions/",
            {"rules": [{"resource": "PLAN", "action": "VIEW", "scope": "ALL_CLUSTERS"}]},
            format="json",
        )
        self.assertEqual(saved.status_code, 200)
        listed = next(item for item in self.client.get("/api/roles/").data if item["id"] == created.data["id"])
        self.assertTrue(listed["may_manage"])
        self.assertIsNone(listed["manage_block"])

    def test_every_role_reports_why_it_is_locked(self):
        self.client.force_authenticate(self.user("hana"))
        listing = self.client.get("/api/roles/").data
        held = next(item for item in listing if item["name"] == "Central coordinator")
        seeded = next(item for item in listing if item["name"] == "Office focal person")
        self.assertEqual(held["manage_block"], "SELF_ROLE")
        self.assertEqual(seeded["manage_block"], "NOT_OWNER")
        self.assertFalse(seeded["may_manage"])

    def test_a_super_administrator_keeps_the_whole_registry(self):
        self.client.force_authenticate(self.user("admin"))
        role = Role.objects.get(name="Office focal person")
        response = self.client.patch(f"/api/roles/{role.id}/", {"description": "Reviewed"}, format="json")
        self.assertEqual(response.status_code, 200)

    def test_nobody_changes_their_own_assignments(self):
        hana = self.user("hana")
        self.client.force_authenticate(hana)
        before = sorted(hana.role_assignments.values_list("role_id", flat=True))

        response = self.client.put(f"/api/users/{hana.id}/assignments/", {"assignments": []}, format="json")
        self.assertEqual(response.status_code, 403)
        self.assertIn("your own role", response.data["detail"])
        self.assertEqual(sorted(hana.role_assignments.values_list("role_id", flat=True)), before)


class SuperuserRoleVisibilityTests(AccountTestCase):
    """Only a super administrator sees the role that grants the whole tenant."""

    def test_a_coordinator_never_sees_the_top_role(self):
        self.client.force_authenticate(self.user("hana"))
        top = Role.objects.get(name="Super administrator")

        listing = self.client.get("/api/roles/").data
        self.assertNotIn("Super administrator", [item["name"] for item in listing])
        self.assertEqual(self.client.get(f"/api/roles/{top.id}/").status_code, 404)

        bootstrap = self.client.get("/api/bootstrap/").data
        self.assertNotIn(top.id, [item["id"] for item in bootstrap["roles"]])

    def test_the_top_role_cannot_be_handed_out_by_somebody_who_cannot_see_it(self):
        self.client.force_authenticate(self.user("hana"))
        top = Role.objects.get(name="Super administrator")
        abebe = self.user("abebe")

        assigned = self.client.put(
            f"/api/users/{abebe.id}/assignments/",
            {"assignments": [{"role_id": top.id, "office_id": None, "cluster_ids": []}]},
            format="json",
        )
        self.assertEqual(assigned.status_code, 400)
        self.assertFalse(abebe.role_assignments.filter(role=top).exists())

        created = self.client.post(
            "/api/users/",
            {"username": "probe-top", "password": "probe-pass", "role_id": top.id},
            format="json",
        )
        self.assertEqual(created.status_code, 400)
        self.assertFalse(User.objects.filter(username="probe-top").exists())

        patched = self.client.patch(f"/api/users/{abebe.id}/", {"role_id": top.id}, format="json")
        self.assertEqual(patched.status_code, 400)
        self.assertFalse(abebe.role_assignments.filter(role=top).exists())

    def test_a_people_row_does_not_name_the_top_role(self):
        hana = self.user("hana")
        top = Role.objects.get(name="Super administrator")
        holder = User.objects.create_user(
            username="top-holder",
            password="probe-pass",
            tenant=hana.tenant,
            subcity=hana.subcity,
        )
        RoleAssignment.objects.create(user=holder, role=top)

        self.client.force_authenticate(hana)
        listing = self.client.get("/api/users/").data["results"]
        row = next(item for item in listing if item["username"] == "top-holder")
        self.assertEqual(row["assignments"], [])

        self.client.force_authenticate(self.user("admin"))
        seen = self.client.get(f"/api/users/{holder.id}/").data["assignments"]
        self.assertEqual([item["role"] for item in seen], ["Super administrator"])

    def test_the_top_role_stays_visible_to_a_super_administrator(self):
        admin = self.user("admin")
        self.client.force_authenticate(admin)

        listing = self.client.get("/api/roles/").data
        top = next(item for item in listing if item["name"] == "Super administrator")
        self.assertTrue(top["is_superuser_role"])

        assignments = self.client.get(f"/api/users/{admin.id}/").data["assignments"]
        self.assertIn("Super administrator", [item["role"] for item in assignments])
