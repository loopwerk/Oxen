from datetime import date, timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from config.testing import make_client, make_passkey
from invoices.models import Invoice
from invoices.periods import periods
from settings.models import Company
from timesheets.models import TimeEntry
from users.models import User

from .models import Client, Project


class ClientTestCase(TestCase):
    admin: User
    acme: Client
    website: Project
    app: Project
    today: date

    @classmethod
    def setUpTestData(cls):
        cls.admin = User.objects.create_user("admin", is_admin=True)
        make_passkey(cls.admin)
        cls.acme = make_client()
        cls.website = Project.objects.create(name="Website", client=cls.acme, hourly_rate=Decimal(100))
        cls.app = Project.objects.create(name="App", client=cls.acme)
        cls.today = timezone.localdate()

    def setUp(self):
        self.client.force_login(self.admin)

    def track(self, project, minutes, days_ago=0):
        day = self.today - timedelta(days=days_ago)
        return TimeEntry.objects.create(user=self.admin, project=project, date=day, minutes=minutes)

    def invoice(self, entry):
        invoice = Invoice(client=self.acme, **Invoice.defaults_for(self.acme))
        invoice.save()
        line = invoice.lines.create(position=1, description="Website", minutes=entry.minutes, unit_price=Decimal(100))
        TimeEntry.objects.filter(pk=entry.pk).update(invoice_line=line)


class CompanyDefaultsTests(ClientTestCase):
    def test_a_new_client_starts_with_the_companys(self):
        Company.objects.update_or_create(
            pk=1,
            defaults={
                "address_country": "BE",
                "default_currency": "USD",
                "default_tax_rate": Decimal(6),
                "default_terms_days": 14,
            },
        )
        expected = {"address_country": "BE", "currency": "USD", "tax_rate": Decimal(6), "terms_days": 14}
        self.assertEqual(Client.company_defaults(), expected)

        form = self.client.get(reverse("clients:create")).context["form"]
        self.assertEqual({name: form.initial[name] for name in expected}, expected)


class StatsTests(ClientTestCase):
    def setUp(self):
        super().setUp()
        self.invoice(self.track(self.website, 60, days_ago=1))
        self.track(self.website, 90)
        self.track(self.app, 30)

    def test_client(self):
        stats = self.acme.stats()
        self.assertEqual(stats["hours"]["all_time"], 180)
        self.assertEqual(stats["hours"]["invoiced"], 60)
        self.assertEqual(stats["hours"]["uninvoiced"], 120)
        self.assertEqual(stats["invoiced_amounts"], {"EUR": Decimal("100.00")})
        # Only the hours with an hourly rate have an amount.
        self.assertEqual(stats["uninvoiced_amount"], Decimal("150.00"))
        self.assertEqual(stats["unrated_projects"], [self.app])
        self.assertTrue(stats["can_invoice"])

    def test_project(self):
        stats = self.website.stats()
        self.assertEqual(stats["hours"]["uninvoiced"], 90)
        self.assertEqual(stats["uninvoiced_amount"], Decimal("150.00"))
        self.assertTrue(stats["can_invoice"])
        self.assertIsNone(self.app.stats()["uninvoiced_amount"])

    def test_nothing_to_invoice_once_archived(self):
        self.website.archive()
        self.assertFalse(self.website.stats()["can_invoice"])
        self.acme.archive()
        self.assertFalse(self.acme.stats()["can_invoice"])


class UninvoicedTests(ClientTestCase):
    def test_only_uninvoiced_hours_on_open_projects(self):
        self.invoice(self.track(self.website, 60, days_ago=1))
        uninvoiced = self.track(self.website, 90)
        archived = Project.objects.create(name="Old", client=self.acme, archived=True)
        self.track(archived, 30)

        self.assertEqual(list(self.acme.uninvoiced_entries()), [uninvoiced])
        self.assertEqual(list(self.acme.uninvoiced_projects()), [self.website])

    def test_per_period(self):
        self.track(self.website, 90)
        all_periods = periods(self.today)
        minutes = self.acme.uninvoiced_minutes(all_periods)
        self.assertEqual((minutes["all"], minutes["this_month"], minutes["last_month"]), (90, 90, 0))
        self.assertFalse(self.acme.uninvoiced_entries(all_periods["last_month"]).exists())
        self.assertFalse(self.acme.uninvoiced_entries(projects=[self.app]).exists())


class ArchiveTests(ClientTestCase):
    def test_archived_clients_get_no_new_projects(self):
        self.acme.archive()
        with self.assertRaisesMessage(ValidationError, "An archived client can't get new projects."):
            Project(name="New", client=self.acme).full_clean()
        response = self.client.get(reverse("clients:create-project", kwargs={"client_id": self.acme.pk}))
        self.assertEqual(response.status_code, 404)

    def test_unarchived_projects(self):
        self.website.archive()
        other = Project.objects.create(name="Other", client=make_client(name="Archived", archived=True))
        self.assertEqual(list(Project.objects.unarchived()), [self.app])
        self.assertFalse(self.website.is_unarchived)
        self.assertFalse(other.is_unarchived)
        self.assertTrue(self.app.is_unarchived)
