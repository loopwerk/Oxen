from datetime import date, timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db.models import Q
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from clients.models import Client, Project
from config.testing import make_client, make_passkey
from timesheets.models import TimeEntry
from users.models import User

from .models import HourLine, Invoice, InvoiceLine
from .periods import periods


class InvoiceTestCase(TestCase):
    admin: User
    acme: Client
    project: Project
    today: date
    year: int

    @classmethod
    def setUpTestData(cls):
        cls.admin = User.objects.create_user("admin", is_admin=True)
        cls.acme = make_client()
        cls.project = Project.objects.create(name="Website", client=cls.acme, hourly_rate=Decimal(100))
        cls.today = timezone.localdate()
        cls.year = cls.today.year

    def new_invoice(self, **fields):
        return Invoice(client=self.acme, **{**Invoice.defaults_for(self.acme), **fields})

    def track(self, minutes=60, days_ago=0):
        return TimeEntry.objects.create(
            user=self.admin, project=self.project, date=self.today - timedelta(days=days_ago), minutes=minutes
        )

    def invoice_from_hours(self):
        invoice = self.new_invoice()
        entries = self.acme.uninvoiced_entries(periods(self.today)["all"], [self.project])
        invoice.save_from_hours(entries, [HourLine(self.project, "Website", Decimal(100))], [])
        return invoice


class NumberTests(InvoiceTestCase):
    def test_assigned_in_sequence(self):
        first = self.new_invoice()
        first.save_with_lines([InvoiceLine(description="Work", quantity=1, unit_price=10)])
        second = self.new_invoice()
        second.save_with_lines([InvoiceLine(description="Work", quantity=1, unit_price=10)])
        self.assertEqual(first.number, f"{self.year}-0001")
        self.assertEqual(second.number, f"{self.year}-0002")

    def test_the_first_invoice_picks_its_number(self):
        invoice = self.new_invoice(number=f"{self.year}-0042")
        invoice.full_clean()
        invoice.save_with_lines([InvoiceLine(description="Work", quantity=1, unit_price=10)])
        later = self.new_invoice()
        later.save_with_lines([InvoiceLine(description="Work", quantity=1, unit_price=10)])
        self.assertEqual(later.number, f"{self.year}-0043")

    def test_later_invoices_cant_pick_one(self):
        self.new_invoice().save_with_lines([InvoiceLine(description="Work", quantity=1, unit_price=10)])
        with self.assertRaisesMessage(ValidationError, "Invoice numbers are assigned automatically."):
            self.new_invoice(number=f"{self.year}-0100").full_clean()

    def test_format(self):
        with self.assertRaisesMessage(ValidationError, f"Use the format {self.year}-0001"):
            self.new_invoice(number="42").full_clean()

    def test_cant_change(self):
        invoice = self.new_invoice()
        invoice.save_with_lines([InvoiceLine(description="Work", quantity=1, unit_price=10)])
        invoice.number = f"{self.year}-0100"
        with self.assertRaisesMessage(ValidationError, "An invoice's number can't change."):
            invoice.full_clean()

    def test_archived_client(self):
        self.acme.archive()
        with self.assertRaisesMessage(ValidationError, "An archived client can't get new invoices."):
            self.new_invoice().full_clean()


class LineTests(InvoiceTestCase):
    def test_needs_a_line(self):
        with self.assertRaisesMessage(ValidationError, "An invoice needs at least one line."):
            self.new_invoice().save_with_lines([])

    def test_from_hours_links_the_hours(self):
        entries = [self.track(60), self.track(30, days_ago=1)]
        invoice = self.invoice_from_hours()

        line = invoice.lines.get()
        self.assertEqual(line.minutes, 90)
        self.assertEqual(line.amount, Decimal("150.00"))
        for entry in entries:
            entry.refresh_from_db()
            self.assertEqual(entry.invoice_line, line)

    def test_removing_a_tracked_line_releases_its_hours(self):
        entry = self.track()
        invoice = self.invoice_from_hours()
        invoice.save_with_lines([InvoiceLine(description="Other", quantity=1, unit_price=10)])

        entry.refresh_from_db()
        self.assertIsNone(entry.invoice_line)
        self.assertEqual([line.description for line in invoice.lines.all()], ["Other"])

    def test_a_tracked_lines_hours_cant_change(self):
        self.track()
        line = self.invoice_from_hours().lines.get()
        line.minutes = 120
        with self.assertRaisesMessage(ValidationError, "A line from tracked hours gets its hours from them."):
            line.full_clean()


class InvoiceViewTests(InvoiceTestCase):
    """The site's invoice pages, on top of the model's methods."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        make_passkey(cls.admin)

    def setUp(self):
        self.client.force_login(self.admin)

    def invoice_data(self, **extra):
        return {
            "number": f"{self.year}-0001",
            "issue_date": self.today.isoformat(),
            "due_date": self.today.isoformat(),
            "subject": "",
            "currency": "EUR",
            "tax_rate": "21",
            "form-TOTAL_FORMS": "0",
            "form-INITIAL_FORMS": "0",
            "form-MIN_NUM_FORMS": "0",
            "form-MAX_NUM_FORMS": "1000",
            **extra,
        }

    def test_create_from_hours(self):
        entry = self.track(90)
        url = reverse("invoices:create-from-hours", kwargs={"client_id": self.acme.pk})
        data = self.invoice_data(
            **{
                "hours-TOTAL_FORMS": "1",
                "hours-INITIAL_FORMS": "0",
                "hours-MIN_NUM_FORMS": "0",
                "hours-MAX_NUM_FORMS": "1000",
                "hours-0-project": self.project.pk,
                "hours-0-description": "Website",
                "hours-0-unit_price": "100",
            }
        )
        response = self.client.post(f"{url}?period=all&projects={self.project.pk}", data)

        invoice = Invoice.objects.get()
        self.assertRedirects(response, reverse("invoices:detail", kwargs={"pk": invoice.pk}))
        entry.refresh_from_db()
        self.assertEqual(entry.invoice_line, invoice.lines.get())

    def test_edit_removes_a_tracked_line(self):
        self.track()
        invoice = self.invoice_from_hours()
        line = invoice.lines.get()
        data = self.invoice_data(
            **{
                "form-TOTAL_FORMS": "2",
                "form-INITIAL_FORMS": "1",
                "form-0-id": line.pk,
                "form-0-description": "Website",
                "form-0-quantity": "1:00",
                "form-0-unit_price": "100",
                "form-0-DELETE": "on",
                "form-1-description": "Other",
                "form-1-quantity": "2",
                "form-1-unit_price": "10",
            }
        )
        response = self.client.post(reverse("invoices:edit", kwargs={"pk": invoice.pk}), data)

        self.assertRedirects(response, reverse("invoices:detail", kwargs={"pk": invoice.pk}))
        self.assertEqual([line.description for line in invoice.lines.all()], ["Other"])


class MoneyTests(InvoiceTestCase):
    def saved(self, lines, **fields):
        invoice = self.new_invoice(**fields)
        invoice.save_with_lines(lines)
        return Invoice.objects.get(pk=invoice.pk)

    def test_hours_are_priced_per_minute_and_rounded(self):
        invoice = self.saved([InvoiceLine(description="Work", minutes=20, unit_price=Decimal(100))])
        self.assertEqual(invoice.lines.get().amount, Decimal("33.33"))

    def test_rounds_half_up(self):
        # 1 minute at 0.30 an hour is exactly 0.005, which half-up makes 0.01 (banker's rounding would make 0.00).
        invoice = self.saved([InvoiceLine(description="Work", minutes=1, unit_price=Decimal("0.30"))])
        self.assertEqual(invoice.lines.get().amount, Decimal("0.01"))

    def test_subtotal_tax_and_total(self):
        invoice = self.saved(
            [
                InvoiceLine(description="Hours", minutes=20, unit_price=Decimal(100)),
                InvoiceLine(description="Things", quantity=2, unit_price=Decimal("10.25")),
            ],
            tax_rate=Decimal(21),
        )
        self.assertEqual(invoice.subtotal, Decimal("53.83"))
        self.assertEqual(invoice.tax, Decimal("11.30"))  # 11.3043
        self.assertEqual(invoice.total, Decimal("65.13"))

    def test_tax_rounds_half_up(self):
        invoice = self.saved([InvoiceLine(description="Thing", quantity=1, unit_price=Decimal("0.01"))], tax_rate=50)
        self.assertEqual(invoice.tax, Decimal("0.01"))  # 0.005

    def test_no_tax(self):
        invoice = self.saved([InvoiceLine(description="Thing", quantity=1, unit_price=Decimal(10))], tax_rate=0)
        self.assertEqual((invoice.tax, invoice.total), (Decimal("0.00"), Decimal("10.00")))

    def test_currencies_without_decimals(self):
        invoice = self.saved(
            [
                InvoiceLine(description="Hours", minutes=90, unit_price=Decimal("100.50")),  # 150.75
                InvoiceLine(description="Thing", quantity=1, unit_price=Decimal("100.50")),  # 100.5
            ],
            currency="JPY",
            tax_rate=Decimal(10),
        )
        hours, thing = invoice.lines.all()
        self.assertEqual((hours.amount, thing.amount), (Decimal(151), Decimal(101)))
        self.assertEqual(invoice.subtotal, Decimal(252))
        self.assertEqual(invoice.tax, Decimal(25))  # 25.2
        self.assertEqual(invoice.total, Decimal(277))


class StatusTests(InvoiceTestCase):
    def invoice(self, due_in_days, paid=False):
        invoice = self.new_invoice(
            issue_date=self.today - timedelta(days=60), due_date=self.today + timedelta(days=due_in_days)
        )
        invoice.save_with_lines([InvoiceLine(description="Work", quantity=1, unit_price=10)])
        if paid:
            invoice.mark_paid(self.today)
        return invoice

    def test_status(self):
        self.assertEqual(self.invoice(5).status, "open")
        self.assertEqual(self.invoice(0).status, "open")  # Due today isn't overdue yet.
        self.assertEqual(self.invoice(-1).status, "overdue")
        self.assertEqual(self.invoice(-1, paid=True).status, "paid")

    def test_filters_agree_with_status(self):
        invoices = [
            self.invoice(5),
            self.invoice(0),
            self.invoice(-1),
            self.invoice(-1, paid=True),
            self.invoice(5, True),
        ]
        for invoice in invoices:
            matching = [
                status
                for status, condition in Invoice.status_filters().items()
                if Invoice.objects.filter(condition, pk=invoice.pk).exists()
            ]
            self.assertEqual(matching, [invoice.status], invoice)

    def test_mark_paid_and_unpaid(self):
        invoice = self.invoice(-1)
        invoice.mark_paid(self.today)
        invoice.refresh_from_db()
        self.assertEqual((invoice.paid_on, invoice.status), (self.today, "paid"))

        invoice.mark_unpaid()
        invoice.refresh_from_db()
        self.assertEqual((invoice.paid_on, invoice.status), (None, "overdue"))


class SaveFromHoursTests(InvoiceTestCase):
    def setUp(self):
        self.other = Project.objects.create(name="App", client=self.acme, hourly_rate=Decimal(50))
        self.all = periods(self.today)["all"]

    def save(self, projects, hour_lines, extra_lines=()):
        invoice = self.new_invoice()
        entries = self.acme.uninvoiced_entries(self.all, projects)
        invoice.save_from_hours(entries, hour_lines, extra_lines)
        return invoice

    def test_extra_lines_follow_the_hour_lines(self):
        self.track(60)
        invoice = self.save(
            [self.project],
            [HourLine(self.project, "Website", Decimal(100))],
            [InvoiceLine(description="Hosting", quantity=1, unit_price=Decimal(20))],
        )
        self.assertEqual(
            [(line.position, line.description) for line in invoice.lines.all()], [(1, "Website"), (2, "Hosting")]
        )

    def test_a_project_without_hours_gets_no_line(self):
        self.track(60)
        invoice = self.save(
            [self.project, self.other],
            [HourLine(self.other, "App", Decimal(50)), HourLine(self.project, "Website", Decimal(100))],
        )
        self.assertEqual([(line.position, line.description) for line in invoice.lines.all()], [(1, "Website")])

    def test_only_the_projects_hours_are_linked(self):
        TimeEntry.objects.create(user=self.admin, project=self.other, date=self.today, minutes=30)
        mine = self.track(60)
        self.save([self.project], [HourLine(self.project, "Website", Decimal(100))])
        self.assertEqual(TimeEntry.objects.filter(invoice_line__isnull=True).count(), 1)
        mine.refresh_from_db()
        self.assertIsNotNone(mine.invoice_line)

    def test_nothing_to_invoice_saves_nothing(self):
        with self.assertRaisesMessage(ValidationError, "An invoice needs at least one line."):
            self.save([self.project], [HourLine(self.project, "Website", Decimal(100))])
        self.assertFalse(Invoice.objects.exists())

    def test_already_invoiced_hours_are_skipped(self):
        self.track(60)
        self.invoice_from_hours()
        with self.assertRaises(ValidationError):
            self.save([self.project], [HourLine(self.project, "Website", Decimal(100))])


class PeriodTests(TestCase):
    def test_around_new_year(self):
        found = periods(date(2027, 1, 15))
        self.assertEqual((found["this_month"].start, found["this_month"].end), (date(2027, 1, 1), date(2027, 1, 31)))
        self.assertEqual((found["last_month"].start, found["last_month"].end), (date(2026, 12, 1), date(2026, 12, 31)))
        self.assertEqual(found["last_month"].subject, "December 2026")
        self.assertEqual(
            (found["this_quarter"].start, found["this_quarter"].end), (date(2027, 1, 1), date(2027, 3, 31))
        )
        self.assertEqual(
            (found["last_quarter"].start, found["last_quarter"].end), (date(2026, 10, 1), date(2026, 12, 31))
        )
        self.assertEqual(found["last_quarter"].subject, "Q4 2026")
        self.assertEqual((found["last_year"].start, found["last_year"].end), (date(2026, 1, 1), date(2026, 12, 31)))

    def test_leap_year(self):
        february = periods(date(2028, 3, 10))["last_month"]
        self.assertEqual((february.start, february.end), (date(2028, 2, 1), date(2028, 2, 29)))

    def test_all_has_no_bounds(self):
        everything = periods(date(2027, 1, 15))["all"]
        self.assertEqual((everything.start, everything.end), (None, None))
        self.assertEqual(str(everything.q()), str(Q()))
