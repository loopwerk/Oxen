import io

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from PIL import Image

from config.testing import make_passkey
from settings.models import Company
from users.models import User


@override_settings(SETUP_TOKEN="the-token")
class SetupTests(TestCase):
    def test_everything_goes_to_setup_until_there_is_a_passkey(self):
        for path in [reverse("timesheets:index"), reverse("settings:index"), "/api/time-entries/"]:
            with self.subTest(path):
                self.assertRedirects(
                    self.client.get(path), reverse("onboarding:account"), fetch_redirect_response=False
                )

    def test_wrong_token(self):
        response = self.client.post(reverse("onboarding:account"), {"token": "wrong", "username": "admin"})
        self.assertFormError(response.context["form"], "token", "That's not the setup token.")
        self.assertFalse(User.objects.exists())

    def test_the_first_user_is_an_admin(self):
        response = self.client.post(reverse("onboarding:account"), {"token": "the-token", "username": "admin"})
        self.assertRedirects(response, reverse("onboarding:account"))
        self.assertTrue(User.objects.get().is_admin)

        # Logged in, to register a passkey.
        self.assertTemplateUsed(self.client.get(reverse("onboarding:account")), "onboarding/passkey.html")

    def test_done_once_there_is_a_passkey(self):
        make_passkey(User.objects.create_user("admin", is_admin=True))
        response = self.client.get(reverse("onboarding:account"))
        self.assertRedirects(response, reverse("timesheets:index"), fetch_redirect_response=False)


class CompanyTests(TestCase):
    admin: User

    @classmethod
    def setUpTestData(cls):
        cls.admin = User.objects.create_user("admin", is_admin=True)
        make_passkey(cls.admin)

    def setUp(self):
        self.client.force_login(self.admin)

    def post(self, logo):
        data = {
            "name": "Loopwerk",
            "address_line_1": "Main Street 1",
            "address_postal_code": "1234 AB",
            "address_city": "Amsterdam",
            "address_country": "NL",
            "default_currency": "EUR",
            "default_tax_rate": "21",
            "default_terms_days": "30",
            "logo": logo,
        }
        return self.client.post(reverse("onboarding:company"), data)

    def test_with_a_logo(self):
        png = io.BytesIO()
        Image.new("RGB", (1, 1)).save(png, "PNG")
        response = self.post(SimpleUploadedFile("logo.png", png.getvalue(), content_type="image/png"))

        self.assertRedirects(response, reverse("timesheets:index"), fetch_redirect_response=False)
        company = Company.load()
        self.assertEqual((company.name, company.logo_type), ("Loopwerk", "image/png"))
        self.assertEqual(bytes(company.logo_data), png.getvalue())

    def test_not_an_image(self):
        response = self.post(SimpleUploadedFile("logo.png", b"not an image", content_type="image/png"))
        self.assertFormError(response.context["form"], "logo", "Upload a PNG, JPEG, WebP or SVG image.")
        self.assertEqual(Company.load().name, "")

    def test_only_once(self):
        Company.objects.update_or_create(pk=1, defaults={"name": "Loopwerk"})
        response = self.client.get(reverse("onboarding:company"))
        self.assertRedirects(response, reverse("timesheets:index"), fetch_redirect_response=False)
