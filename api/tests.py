from datetime import date
from decimal import Decimal

from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from clients.models import Client, Project
from config.testing import make_client, make_passkey
from invoices.models import Invoice
from settings.models import Company
from timesheets.models import TimeEntry
from users.models import User
from users.passkeys import reset_passkeys

from .models import ApiKey
from .serializers import TimeEntryUpdateSerializer


class ApiTestCase(TestCase):
    admin: User
    user: User
    acme: Client
    project: Project
    other_project: Project
    today: date

    @classmethod
    def setUpTestData(cls):
        cls.admin = User.objects.create_user("admin", is_admin=True)
        make_passkey(cls.admin)
        cls.user = User.objects.create_user("user")
        cls.acme = make_client()
        cls.project = Project.objects.create(name="Website", client=cls.acme, hourly_rate=Decimal(100))
        cls.other_project = Project.objects.create(name="App", client=cls.acme, hourly_rate=Decimal(120))
        cls.user.projects.add(cls.project)
        cls.today = timezone.localdate()

    def api(self, user, read_only=False):
        _, raw_key = ApiKey.objects.create_key(user, "Test", read_only)
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {raw_key}")
        return client

    def invoice_from_hours(self, **extra):
        """For admins: `self.client` is their API client."""
        response = self.client.post(
            "/api/invoices/from-hours/",
            {"client": self.acme.pk, "period": "all", "projects": [self.project.pk], **extra},
        )
        self.assertEqual(response.status_code, 201, response.json())
        return response.json()

    def track(self, user, project, minutes=60):
        return TimeEntry.objects.create(user=user, project=project, date=self.today, minutes=minutes)


class AuthenticationTests(ApiTestCase):
    def test_no_key(self):
        response = APIClient().get("/api/time-entries/")
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response["WWW-Authenticate"], "Bearer")

    def test_wrong_key(self):
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION="Bearer oxen_wrong")
        self.assertEqual(client.get("/api/time-entries/").status_code, 401)

    def test_inactive_user(self):
        client = self.api(self.user)
        User.objects.filter(pk=self.user.pk).update(is_active=False)
        self.assertEqual(client.get("/api/time-entries/").status_code, 401)

    def test_marks_the_key_used(self):
        client = self.api(self.user)
        client.get("/api/time-entries/")
        self.assertIsNotNone(ApiKey.objects.get().last_used_at)

    def test_resetting_passkeys_deletes_api_keys(self):
        self.api(self.user)
        reset_passkeys(self.user)
        self.assertFalse(ApiKey.objects.exists())


class KeyScopeTests(ApiTestCase):
    def entry(self):
        return {"project": self.project.pk, "date": self.today.isoformat(), "minutes": 60}

    def test_read_only_key_reads(self):
        self.assertEqual(self.api(self.user, read_only=True).get("/api/time-entries/").status_code, 200)

    def test_read_only_key_cant_write(self):
        response = self.api(self.user, read_only=True).post("/api/time-entries/", self.entry())
        self.assertEqual(response.status_code, 403)
        self.assertFalse(TimeEntry.objects.exists())


class PermissionTests(ApiTestCase):
    def test_admin_only(self):
        client = self.api(self.user)
        for path in ["clients/", "invoices/", "users/", "company/"]:
            with self.subTest(path):
                self.assertEqual(client.get(f"/api/{path}").status_code, 403)

    def test_users_see_their_projects_without_rates(self):
        response = self.api(self.user).get("/api/projects/")
        self.assertEqual(
            response.json()["results"],
            [
                {
                    "id": self.project.pk,
                    "name": "Website",
                    "client": self.acme.pk,
                    "client_name": "Acme",
                    "archived": False,
                }
            ],
        )

    def test_users_cant_change_projects(self):
        response = self.api(self.user).patch(f"/api/projects/{self.project.pk}/", {"name": "Site"})
        self.assertEqual(response.status_code, 403)

    def test_admins_see_rates(self):
        response = self.api(self.admin).get(f"/api/projects/{self.project.pk}/")
        self.assertEqual(response.json()["hourly_rate"], "100.00")


class TimeEntryTests(ApiTestCase):
    def test_users_track_their_own_time(self):
        response = self.api(self.user).post(
            "/api/time-entries/", {"project": self.project.pk, "date": self.today.isoformat(), "minutes": 90}
        )
        self.assertEqual(response.status_code, 201, response.json())
        self.assertEqual(TimeEntry.objects.get().user, self.user)

    def test_only_admins_track_time_for_others(self):
        entry = {"user": self.user.pk, "project": self.project.pk, "date": self.today.isoformat(), "minutes": 90}
        response = self.api(User.objects.create_user("someone")).post("/api/time-entries/", entry)
        self.assertEqual(response.status_code, 400)
        self.assertIn("user", response.json())

        self.assertEqual(self.api(self.admin).post("/api/time-entries/", entry).status_code, 201)

    def test_users_only_see_their_own(self):
        self.track(self.user, self.project)
        self.track(self.admin, self.project)
        response = self.api(self.user).get("/api/time-entries/")
        self.assertEqual([entry["user"] for entry in response.json()["results"]], [self.user.pk])

    def test_filters(self):
        self.track(self.admin, self.project)
        self.track(self.admin, self.other_project)
        client = self.api(self.admin)
        response = client.get("/api/time-entries/", {"project": self.other_project.pk})
        self.assertEqual([entry["project"] for entry in response.json()["results"]], [self.other_project.pk])
        self.assertEqual(client.get("/api/time-entries/", {"date_after": "yesterday"}).status_code, 400)
        self.assertEqual(client.get("/api/time-entries/", {"project": "²"}).status_code, 400)

    def test_unassigned_project(self):
        response = self.api(self.user).post(
            "/api/time-entries/", {"project": self.other_project.pk, "date": self.today.isoformat(), "minutes": 60}
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), {"project": ["user isn't assigned to this project."]})

    def test_invoiced_hours_cant_change(self):
        entry = self.track(self.user, self.project)
        invoice = Invoice(client=self.acme, **Invoice.defaults_for(self.acme))
        invoice.save()
        line = invoice.lines.create(position=1, description="Website", minutes=60, unit_price=Decimal(100))
        TimeEntry.objects.filter(pk=entry.pk).update(invoice_line=line)

        client = self.api(self.user)
        response = client.patch(f"/api/time-entries/{entry.pk}/", {"minutes": 30})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(client.delete(f"/api/time-entries/{entry.pk}/").status_code, 400)
        self.assertEqual(TimeEntry.objects.get().minutes, 60)


class InvoiceTests(ApiTestCase):
    def setUp(self):
        self.client = self.api(self.admin)

    def test_free_form(self):
        response = self.client.post(
            "/api/invoices/",
            {"client": self.acme.pk, "lines": [{"description": "Work", "quantity": "2", "unit_price": "50"}]},
        )
        self.assertEqual(response.status_code, 201, response.json())
        invoice = response.json()
        self.assertEqual(invoice["number"], f"{self.today.year}-0001")
        self.assertEqual(invoice["subtotal"], "100.00")
        self.assertEqual(invoice["total"], "121.00")
        self.assertEqual(invoice["status"], "open")

    def test_line_errors(self):
        response = self.client.post(
            "/api/invoices/",
            {"client": self.acme.pk, "lines": [{"description": "Work", "unit_price": "50"}]},
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), {"lines": [{"__all__": ["A line has either hours or a quantity."]}]})

    def from_hours(self):
        response = self.client.post(
            "/api/invoices/from-hours/", {"client": self.acme.pk, "period": "all", "projects": [self.project.pk]}
        )
        self.assertEqual(response.status_code, 201, response.json())
        return response.json()

    def test_from_hours(self):
        entry = self.track(self.user, self.project, minutes=90)
        invoice = self.from_hours()

        [line] = invoice["lines"]
        self.assertEqual(line["description"], "Website")
        self.assertEqual(line["minutes"], 90)
        self.assertEqual(line["amount"], "150.00")
        self.assertTrue(line["tracked"])
        entry.refresh_from_db()
        self.assertEqual(entry.invoice_line_id, line["id"])

    def test_from_hours_without_hours(self):
        response = self.client.post(
            "/api/invoices/from-hours/", {"client": self.acme.pk, "period": "all", "projects": [self.project.pk]}
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), {"projects": ["Pick projects of this client with uninvoiced hours."]})

    def test_tracked_line(self):
        self.track(self.user, self.project)
        invoice = self.from_hours()
        url = f"/api/invoices/{invoice['id']}/"
        line_id = invoice["lines"][0]["id"]

        response = self.client.patch(url, {"lines": [{"id": line_id, "description": "Site"}]})
        self.assertEqual(response.status_code, 200, response.json())
        self.assertEqual(response.json()["lines"][0]["description"], "Site")

        response = self.client.patch(url, {"lines": [{"description": "Other", "quantity": "1", "unit_price": "10"}]})
        self.assertEqual(response.status_code, 200, response.json())
        self.assertEqual([line["description"] for line in response.json()["lines"]], ["Other"])


class UserTests(ApiTestCase):
    def test_create(self):
        response = self.api(self.admin).post(
            "/api/users/", {"username": "new", "name": "New", "projects": [self.project.pk]}
        )
        self.assertEqual(response.status_code, 201, response.json())
        self.assertEqual(response.json()["has_passkey"], False)
        self.assertEqual(list(User.objects.get(username="new").projects.all()), [self.project])

    def test_usernames_are_normalized(self):
        response = self.api(self.admin).post("/api/users/", {"username": "\ufb01le"})
        self.assertEqual(response.status_code, 201, response.json())
        self.assertEqual(response.json()["username"], "file")

    def test_not_yourself(self):
        response = self.api(self.admin).patch(f"/api/users/{self.admin.pk}/", {"is_admin": False})
        self.assertEqual(response.status_code, 403)

    def test_me(self):
        response = self.api(self.user).patch("/api/users/me/", {"name": "Me", "is_admin": True})
        self.assertEqual(response.status_code, 200)
        self.user.refresh_from_db()
        self.assertEqual(self.user.name, "Me")
        self.assertFalse(self.user.is_admin)

    def test_assignments_to_archived_projects_stay(self):
        self.project.archive()
        response = self.api(self.admin).patch(
            f"/api/users/{self.user.pk}/", {"projects": [self.other_project.pk]}, format="json"
        )
        self.assertEqual(response.status_code, 200, response.json())
        self.assertEqual(set(self.user.projects.all()), {self.project, self.other_project})


class TimeEntryFilterTests(ApiTestCase):
    def test_filters(self):
        other_client = make_client(name="Other")
        elsewhere = Project.objects.create(name="Elsewhere", client=other_client)
        old = TimeEntry.objects.create(user=self.admin, project=self.project, date=date(2020, 1, 10), minutes=60)
        recent = TimeEntry.objects.create(user=self.user, project=self.project, date=date(2020, 2, 10), minutes=60)
        other = TimeEntry.objects.create(user=self.admin, project=elsewhere, date=date(2020, 3, 10), minutes=60)
        invoice = Invoice(client=self.acme, **Invoice.defaults_for(self.acme))
        invoice.save()
        line = invoice.lines.create(position=1, description="Website", minutes=60, unit_price=Decimal(100))
        TimeEntry.objects.filter(pk=old.pk).update(invoice_line=line)

        client = self.api(self.admin)

        def ids(**params):
            return [entry["id"] for entry in client.get("/api/time-entries/", params).json()["results"]]

        self.assertEqual(ids(), [old.pk, recent.pk, other.pk])
        self.assertEqual(ids(user=self.user.pk), [recent.pk])
        self.assertEqual(ids(client=other_client.pk), [other.pk])
        self.assertEqual(ids(date_after="2020-02-10"), [recent.pk, other.pk])
        self.assertEqual(ids(date_before="2020-02-10"), [old.pk, recent.pk])
        self.assertEqual(ids(invoiced="true"), [old.pk])
        self.assertEqual(ids(invoiced="false"), [recent.pk, other.pk])

    def test_invalid_parameters(self):
        client = self.api(self.admin)
        for params in ({"user": "x"}, {"client": "x"}, {"date_before": "2020-13-01"}, {"invoiced": "yes"}):
            with self.subTest(params):
                self.assertEqual(client.get("/api/time-entries/", params).status_code, 400)

    def test_an_update_leaves_the_invoice_link_alone(self):
        entry = self.track(self.user, self.project)
        stale = TimeEntry.objects.get(pk=entry.pk)
        invoice = Invoice(client=self.acme, **Invoice.defaults_for(self.acme))
        invoice.save()
        line = invoice.lines.create(position=1, description="Website", minutes=60, unit_price=Decimal(100))
        TimeEntry.objects.filter(pk=entry.pk).update(invoice_line=line)

        # Invoiced after the entry was loaded, as if between the check and the save.
        TimeEntryUpdateSerializer(stale).update(stale, {"notes": "Late"})
        entry.refresh_from_db()
        self.assertEqual((entry.invoice_line_id, entry.notes), (line.pk, "Late"))


class ClientTests(ApiTestCase):
    def test_new_clients_start_with_the_companys_defaults(self):
        company = Company.load()
        company.default_currency, company.default_tax_rate, company.default_terms_days = "USD", Decimal(5), 14
        company.address_country = "US"
        company.save()

        response = self.api(self.admin).post(
            "/api/clients/",
            {"name": "New", "address_line_1": "Street 1", "address_postal_code": "1", "address_city": "Town"},
        )
        self.assertEqual(response.status_code, 201, response.json())
        created = response.json()
        self.assertEqual(
            (created["currency"], created["tax_rate"], created["terms_days"], created["address_country"]),
            ("USD", "5.00", 14, "US"),
        )

    def test_given_values_win(self):
        response = self.api(self.admin).post(
            "/api/clients/",
            {
                "name": "New",
                "address_line_1": "Street 1",
                "address_postal_code": "1",
                "address_city": "Town",
                "address_country": "NL",
                "currency": "EUR",
                "tax_rate": "0",
                "terms_days": 7,
            },
        )
        self.assertEqual(response.status_code, 201, response.json())
        self.assertEqual((response.json()["currency"], response.json()["terms_days"]), ("EUR", 7))


class CompanyTests(ApiTestCase):
    def test_read_and_update(self):
        Company.objects.update_or_create(
            pk=1,
            defaults={
                "name": "Old",
                "address_line_1": "Street 1",
                "address_postal_code": "1234 AB",
                "address_city": "Town",
                "address_country": "NL",
                "default_currency": "EUR",
            },
        )
        client = self.api(self.admin)
        response = client.patch("/api/company/", {"name": "Loopwerk", "default_terms_days": 14})
        self.assertEqual(response.status_code, 200, response.json())
        self.assertEqual(Company.load().name, "Loopwerk")
        self.assertEqual(client.get("/api/company/").json()["default_terms_days"], 14)

    def test_admin_only(self):
        self.assertEqual(self.api(self.user).get("/api/company/").status_code, 403)


class InvoiceDetailTests(ApiTestCase):
    def setUp(self):
        self.client = self.api(self.admin)

    def create(self, **extra):
        response = self.client.post(
            "/api/invoices/",
            {"client": self.acme.pk, "lines": [{"description": "Work", "quantity": "1", "unit_price": "100"}], **extra},
        )
        self.assertEqual(response.status_code, 201, response.json())
        return response.json()

    def test_patching_the_header_keeps_the_lines(self):
        invoice = self.create()
        response = self.client.patch(f"/api/invoices/{invoice['id']}/", {"subject": "March", "tax_rate": "0"})
        self.assertEqual(response.status_code, 200, response.json())
        updated = response.json()
        self.assertEqual((updated["subject"], updated["total"]), ("March", "100.00"))
        self.assertEqual([line["id"] for line in updated["lines"]], [line["id"] for line in invoice["lines"]])

    def test_the_number_and_client_cant_change(self):
        invoice = self.create()
        other = make_client(name="Other")
        self.client.patch(f"/api/invoices/{invoice['id']}/", {"number": "1999-0001", "client": other.pk})
        stored = Invoice.objects.get()
        self.assertEqual((stored.number, stored.client), (invoice["number"], self.acme))

    def test_unknown_and_duplicate_lines(self):
        invoice = self.create()
        line_id = invoice["lines"][0]["id"]
        url = f"/api/invoices/{invoice['id']}/"
        for lines in (
            [{"id": line_id + 1000, "description": "Nope"}],
            [{"id": line_id, "description": "Once"}, {"id": line_id, "description": "Twice"}],
        ):
            with self.subTest(lines):
                response = self.client.patch(url, {"lines": lines})
                self.assertEqual(response.status_code, 400)
                self.assertIn("id", str(response.json()["lines"]))
        self.assertEqual(Invoice.objects.get().lines.get().description, "Work")

    def test_an_invoice_needs_a_line(self):
        invoice = self.create()
        response = self.client.patch(f"/api/invoices/{invoice['id']}/", {"lines": []})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(Invoice.objects.get().lines.count(), 1)

    def test_mark_paid_and_unpaid(self):
        invoice = self.create()
        response = self.client.post(f"/api/invoices/{invoice['id']}/mark-paid/", {"paid_on": "2026-02-03"})
        self.assertEqual((response.json()["status"], response.json()["paid_on"]), ("paid", "2026-02-03"))

        response = self.client.post(f"/api/invoices/{invoice['id']}/mark-paid/", {})
        self.assertEqual(response.json()["paid_on"], self.today.isoformat())

        response = self.client.post(f"/api/invoices/{invoice['id']}/mark-unpaid/")
        self.assertEqual((response.json()["status"], response.json()["paid_on"]), ("open", None))

    def test_pdf(self):
        invoice = self.create()
        response = self.client.get(f"/api/invoices/{invoice['id']}/pdf/", HTTP_ACCEPT="text/html")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/pdf")
        self.assertTrue(response.content.startswith(b"%PDF"))
        self.assertIn(invoice["number"], response["Content-Disposition"])

    def test_deleting_releases_the_hours(self):
        entry = self.track(self.user, self.project)
        invoice = self.invoice_from_hours()
        self.assertEqual(self.client.delete(f"/api/invoices/{invoice['id']}/").status_code, 204)
        entry.refresh_from_db()
        self.assertIsNone(entry.invoice_line_id)


class FromHoursTests(ApiTestCase):
    def setUp(self):
        self.client = self.api(self.admin)

    def post(self, **data):
        return self.client.post("/api/invoices/from-hours/", {"client": self.acme.pk, **data})

    def test_defaults_to_the_projects_name_and_rate(self):
        self.track(self.user, self.project, 90)
        invoice = self.invoice_from_hours()
        self.assertEqual([(line["description"], line["amount"]) for line in invoice["lines"]], [("Website", "150.00")])
        self.assertEqual(invoice["subtotal"], "150.00")
        self.assertEqual(invoice["total"], "181.50")

    def test_custom_lines_and_extra_lines(self):
        self.track(self.user, self.project, 60)
        invoice = self.invoice_from_hours(
            hour_lines=[{"project": self.project.pk, "description": "Build", "unit_price": "80"}],
            extra_lines=[{"description": "Hosting", "quantity": "1", "unit_price": "20"}],
            subject="Spring",
        )
        self.assertEqual(
            [(line["description"], line["amount"], line["tracked"]) for line in invoice["lines"]],
            [("Build", "80.00", True), ("Hosting", "20.00", False)],
        )
        self.assertEqual((invoice["subtotal"], invoice["subject"]), ("100.00", "Spring"))

    def test_the_period_decides_which_hours(self):
        old = TimeEntry.objects.create(user=self.user, project=self.project, date=date(2000, 1, 1), minutes=60)
        response = self.post(period="this_month", projects=[self.project.pk])
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.json(), {"__all__": ["There are no uninvoiced hours for these projects in that period."]}
        )
        old.refresh_from_db()
        self.assertIsNone(old.invoice_line_id)

        self.track(self.user, self.project, 30)
        invoice = self.invoice_from_hours(period="this_month")
        self.assertEqual(invoice["lines"][0]["minutes"], 30)
        old.refresh_from_db()
        self.assertIsNone(old.invoice_line_id)

    def test_no_hours_in_the_period(self):
        self.track(self.user, self.project)
        TimeEntry.objects.create(user=self.user, project=self.other_project, date=date(2000, 1, 1), minutes=60)
        response = self.post(period="this_month", projects=[self.project.pk, self.other_project.pk])
        self.assertEqual(response.status_code, 201, response.json())  # The other project just gets no line.
        self.assertEqual(len(response.json()["lines"]), 1)

        response = self.post(period="last_year", projects=[self.other_project.pk])
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.json(), {"__all__": ["There are no uninvoiced hours for these projects in that period."]}
        )

    def test_a_project_without_a_rate_needs_a_price(self):
        unrated = Project.objects.create(name="Unrated", client=self.acme)
        self.track(self.user, unrated)
        response = self.post(period="all", projects=[unrated.pk])
        self.assertEqual(response.status_code, 400)
        self.assertIn("hour_lines", response.json())

        response = self.post(
            period="all",
            projects=[unrated.pk],
            hour_lines=[{"project": unrated.pk, "description": "Unrated", "unit_price": "40"}],
        )
        self.assertEqual(response.status_code, 201, response.json())
        self.assertEqual(response.json()["lines"][0]["amount"], "40.00")

    def test_lines_only_for_the_chosen_projects(self):
        self.track(self.user, self.project)
        response = self.post(
            period="all",
            projects=[self.project.pk],
            hour_lines=[{"project": self.other_project.pk, "description": "X", "unit_price": "1"}],
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("hour_lines", response.json())

    def test_projects_of_other_clients(self):
        elsewhere = Project.objects.create(name="Elsewhere", client=make_client(name="Other"), hourly_rate=Decimal(1))
        self.track(self.admin, elsewhere)
        response = self.post(period="all", projects=[elsewhere.pk])
        self.assertEqual(response.status_code, 400)
        self.assertEqual(TimeEntry.objects.filter(invoice_line__isnull=False).count(), 0)

    def test_invoiced_hours_arent_invoiced_twice(self):
        self.track(self.user, self.project)
        self.invoice_from_hours()
        self.assertEqual(self.post(period="all", projects=[self.project.pk]).status_code, 400)
