from django.test import TestCase
from django.urls import reverse

from api.models import ApiKey
from config.testing import make_passkey
from users.models import User


class SettingsAccessTests(TestCase):
    admin: User
    user: User

    @classmethod
    def setUpTestData(cls):
        cls.admin = User.objects.create_user("admin", is_admin=True)
        make_passkey(cls.admin)
        cls.user = User.objects.create_user("user")

    def test_users_have_api_keys_and_about(self):
        self.client.force_login(self.user)
        self.assertRedirects(self.client.get(reverse("settings:index")), reverse("settings:api-keys"))

        response = self.client.get(reverse("settings:api-keys"))
        self.assertContains(response, reverse("settings:about"))
        self.assertNotContains(response, reverse("settings:company"))
        self.assertEqual(self.client.get(reverse("settings:about")).status_code, 200)
        self.assertEqual(self.client.get(reverse("settings:company")).status_code, 403)

    def test_admins_start_at_the_company(self):
        self.client.force_login(self.admin)
        self.assertRedirects(self.client.get(reverse("settings:index")), reverse("settings:company"))


class ApiKeyPageTests(TestCase):
    user: User

    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user("user")
        make_passkey(cls.user)

    def setUp(self):
        self.client.force_login(self.user)

    def test_create(self):
        response = self.client.post(reverse("settings:api-key-create"), {"name": "Script", "access": "full"})

        api_key = ApiKey.objects.get()
        self.assertEqual((api_key.user, api_key.name, api_key.read_only), (self.user, "Script", False))
        raw_key = response.context["raw_key"]
        self.assertTrue(raw_key.startswith(api_key.prefix))
        self.assertContains(response, raw_key)

        # Only its start is shown again.
        response = self.client.get(reverse("settings:api-keys"))
        self.assertContains(response, api_key.prefix)
        self.assertNotContains(response, raw_key)

    def test_delete(self):
        api_key, _ = ApiKey.objects.create_key(self.user, "Script", read_only=True)
        response = self.client.post(reverse("settings:api-key-delete", kwargs={"pk": api_key.pk}))
        self.assertRedirects(response, reverse("settings:api-keys"))
        self.assertFalse(ApiKey.objects.exists())

    def test_only_your_own(self):
        other, _ = ApiKey.objects.create_key(User.objects.create_user("other"), "Theirs", read_only=True)
        self.assertNotContains(self.client.get(reverse("settings:api-keys")), "Theirs")
        response = self.client.post(reverse("settings:api-key-delete", kwargs={"pk": other.pk}))
        self.assertEqual(response.status_code, 404)
        self.assertTrue(ApiKey.objects.exists())
