from datetime import date, timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.test import TestCase
from django.utils import timezone

from clients.models import Client, Project
from config.testing import make_client
from invoices.models import Invoice
from users.models import User

from .forms import WeekForm
from .models import TimeEntry


class TimeEntryRulesTests(TestCase):
    user: User
    acme: Client
    project: Project
    today: date

    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user("user")
        cls.acme = make_client()
        cls.project = Project.objects.create(name="Website", client=cls.acme, hourly_rate=Decimal(100))
        cls.user.projects.add(cls.project)
        cls.today = timezone.localdate()

    def entry(self, **fields):
        return TimeEntry(**{"user": self.user, "project": self.project, "date": self.today, "minutes": 60, **fields})

    def test_valid(self):
        self.entry().full_clean()

    def test_no_minutes(self):
        with self.assertRaisesMessage(ValidationError, "Hours must be more than 0:00."):
            self.entry(minutes=0).full_clean()

    def test_unassigned_project(self):
        other = Project.objects.create(name="App", client=self.acme)
        with self.assertRaisesMessage(ValidationError, "user isn't assigned to this project."):
            self.entry(project=other).full_clean()

    def test_archived_project(self):
        self.project.archive()
        with self.assertRaisesMessage(ValidationError, "This project is archived."):
            self.entry().full_clean()

    def test_archived_client(self):
        self.acme.archive()
        with self.assertRaisesMessage(ValidationError, "This project is archived."):
            self.entry().full_clean()

    def test_invoiced_hours_cant_change(self):
        entry = self.entry()
        entry.save()
        invoice = Invoice(client=self.acme, **Invoice.defaults_for(self.acme))
        invoice.save()
        line = invoice.lines.create(position=1, description="Website", minutes=60, unit_price=Decimal(100))
        TimeEntry.objects.filter(pk=entry.pk).update(invoice_line=line)
        entry.refresh_from_db()

        entry.minutes = 90
        with self.assertRaisesMessage(ValidationError, "These hours are invoiced"):
            entry.full_clean()
        with self.assertRaisesMessage(ValidationError, "These hours are invoiced"):
            entry.check_editable()

    def test_hours_on_archived_project_cant_change(self):
        entry = self.entry()
        entry.save()
        self.project.archive()
        with self.assertRaisesMessage(ValidationError, "archived or unassigned project"):
            entry.check_editable()


class WeekFormTests(TestCase):
    user: User
    project: Project
    monday: date
    cell: str

    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user("user")
        cls.project = Project.objects.create(name="Website", client=make_client())
        cls.user.projects.add(cls.project)
        today = timezone.localdate()
        cls.monday = today - timedelta(days=today.weekday())
        cls.cell = f"{cls.project.pk}-{cls.monday.isoformat()}"

    def submit(self, value):
        form = WeekForm(data={self.cell: value}, user=self.user, monday=self.monday)
        if form.is_valid():
            form.save()
        return form

    def test_creates_changes_and_deletes(self):
        self.assertTrue(self.submit("1:30").is_valid())
        self.assertEqual(TimeEntry.objects.get().minutes, 90)

        self.assertTrue(self.submit("2").is_valid())
        self.assertEqual(TimeEntry.objects.get().minutes, 120)

        self.assertTrue(self.submit("0").is_valid())
        self.assertFalse(TimeEntry.objects.exists())
