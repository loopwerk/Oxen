from django.test import TestCase
from django.urls import reverse

from clients.models import Client, Project
from config.testing import make_client, make_passkey

from .models import User


class ProjectsTests(TestCase):
    admin: User
    user: User
    acme: Client
    website: Project
    app: Project
    old: Project

    @classmethod
    def setUpTestData(cls):
        cls.admin = User.objects.create_user("admin", is_admin=True)
        make_passkey(cls.admin)
        cls.user = User.objects.create_user("user")
        cls.acme = make_client()
        cls.website = Project.objects.create(name="Website", client=cls.acme)
        cls.app = Project.objects.create(name="App", client=cls.acme)
        cls.old = Project.objects.create(name="Old", client=cls.acme, archived=True)

    def test_trackable_projects(self):
        self.user.projects.set([self.website, self.old])
        self.assertEqual(list(self.user.trackable_projects()), [self.website])
        self.assertEqual(set(self.admin.trackable_projects()), {self.website, self.app})

    def test_set_projects_keeps_archived_assignments(self):
        self.user.projects.set([self.website, self.old])
        self.user.set_projects([self.app])
        self.assertEqual(set(self.user.projects.all()), {self.app, self.old})

    def test_edit_form(self):
        self.user.projects.set([self.website, self.old])
        self.client.force_login(self.admin)
        response = self.client.post(
            reverse("settings:user-edit", kwargs={"pk": self.user.pk}),
            {"name": "User", "is_active": "on", "projects": [self.app.pk]},
        )
        self.assertRedirects(response, reverse("settings:users"))
        self.assertEqual(set(self.user.projects.all()), {self.app, self.old})

    def test_edit_self_as_one_of_several_admins(self):
        other = User.objects.create_user("other", is_admin=True)
        self.client.force_login(self.admin)
        url = reverse("settings:user-edit", kwargs={"pk": self.admin.pk})
        self.assertNotContains(self.client.get(url), "is_active")
        self.assertContains(self.client.get(url), "is_admin")

        response = self.client.post(url, {"name": "Admin"})
        self.assertRedirects(response, reverse("timesheets:index"), fetch_redirect_response=False)
        self.admin.refresh_from_db()
        self.assertFalse(self.admin.is_admin)
        self.assertTrue(self.admin.is_active)
        self.assertTrue(other.is_admin)

    def test_only_admin_cannot_edit_own_role(self):
        self.client.force_login(self.admin)
        url = reverse("settings:user-edit", kwargs={"pk": self.admin.pk})
        self.assertNotContains(self.client.get(url), "is_admin")
        self.client.post(url, {"name": "Admin"})
        self.admin.refresh_from_db()
        self.assertTrue(self.admin.is_admin)

    def test_create_form(self):
        self.client.force_login(self.admin)
        response = self.client.post(
            reverse("settings:user-create"), {"username": "new", "name": "New", "projects": [self.website.pk]}
        )
        new = User.objects.get(username="new")
        self.assertRedirects(response, reverse("settings:user-setup-link", kwargs={"pk": new.pk}))
        self.assertEqual(list(new.projects.all()), [self.website])
        self.assertFalse(new.has_usable_password())
