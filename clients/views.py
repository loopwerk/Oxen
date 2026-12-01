from django.contrib import messages
from django.db.models import Prefetch, Q
from django.shortcuts import get_object_or_404, redirect
from django.template.response import TemplateResponse
from django.utils.decorators import method_decorator
from django.views import View

from users.decorators import admin_required

from .forms import ClientForm, ProjectForm
from .models import Client, Project


@method_decorator(admin_required, name="dispatch")
class ClientListView(View):
    """Active clients with their active projects, or with ?status=archived, what's archived."""

    def get(self, request, *args, **kwargs):
        archived = request.GET.get("status") == "archived"
        if archived:
            # An archived project of an active client is listed under that client.
            clients = Client.objects.filter(Q(archived=True) | Q(projects__archived=True)).distinct()
            projects = Project.objects.filter(Q(archived=True) | Q(client__archived=True))
        else:
            clients = Client.objects.filter(archived=False)
            projects = Project.objects.filter(archived=False)

        clients = clients.prefetch_related(Prefetch("projects", queryset=projects, to_attr="listed_projects"))
        context = {"clients": clients, "archived": archived}

        if not archived and not clients:
            context["all_archived"] = Client.objects.exists()

        return TemplateResponse(request, "clients/index.html", context)


@method_decorator(admin_required, name="dispatch")
class ClientCreateView(View):
    def get(self, request, *args, **kwargs):
        form = ClientForm(initial=Client.company_defaults())
        return TemplateResponse(request, "clients/client_form.html", {"form": form})

    def post(self, request, *args, **kwargs):
        form = ClientForm(data=request.POST)
        if form.is_valid():
            form.save()
            return redirect("clients:index")

        return TemplateResponse(request, "clients/client_form.html", {"form": form})


@method_decorator(admin_required, name="dispatch")
class ClientDetailView(View):
    def get(self, request, pk, *args, **kwargs):
        client = get_object_or_404(Client, pk=pk)
        return TemplateResponse(request, "clients/client_detail.html", {"client": client, **client.stats()})


@method_decorator(admin_required, name="dispatch")
class ClientEditView(View):
    def get(self, request, pk, *args, **kwargs):
        client = get_object_or_404(Client, pk=pk)
        form = ClientForm(instance=client)
        return TemplateResponse(request, "clients/client_form.html", {"form": form, "client": client})

    def post(self, request, pk, *args, **kwargs):
        client = get_object_or_404(Client, pk=pk)
        form = ClientForm(data=request.POST, instance=client)
        if form.is_valid():
            form.save()
            messages.success(request, f"{client} is saved.")
            return redirect("clients:client", pk=client.pk)

        return TemplateResponse(request, "clients/client_form.html", {"form": form, "client": client})


@method_decorator(admin_required, name="dispatch")
class ClientArchiveView(View):
    def post(self, request, pk, *args, **kwargs):
        client = get_object_or_404(Client, pk=pk)
        client.archive()
        messages.success(request, f"{client} is archived.")
        return redirect("clients:client", pk=client.pk)


@method_decorator(admin_required, name="dispatch")
class ClientUnarchiveView(View):
    def post(self, request, pk, *args, **kwargs):
        client = get_object_or_404(Client, pk=pk)
        client.unarchive()
        messages.success(request, f"{client} is unarchived.")
        return redirect("clients:client", pk=client.pk)


@method_decorator(admin_required, name="dispatch")
class ProjectCreateView(View):
    def get(self, request, client_id, *args, **kwargs):
        client = get_object_or_404(Client, pk=client_id, archived=False)
        form = ProjectForm(instance=Project(client=client))
        return TemplateResponse(request, "clients/project_form.html", {"form": form, "client": client})

    def post(self, request, client_id, *args, **kwargs):
        client = get_object_or_404(Client, pk=client_id, archived=False)
        form = ProjectForm(data=request.POST, instance=Project(client=client))
        if form.is_valid():
            form.save()
            return redirect("clients:index")

        return TemplateResponse(request, "clients/project_form.html", {"form": form, "client": client})


@method_decorator(admin_required, name="dispatch")
class ProjectDetailView(View):
    def get(self, request, pk, *args, **kwargs):
        project = get_object_or_404(Project.objects.select_related("client"), pk=pk)
        return TemplateResponse(request, "clients/project_detail.html", {"project": project, **project.stats()})


@method_decorator(admin_required, name="dispatch")
class ProjectEditView(View):
    def get(self, request, pk, *args, **kwargs):
        project = get_object_or_404(Project.objects.select_related("client"), pk=pk)
        form = ProjectForm(instance=project)
        return TemplateResponse(request, "clients/project_form.html", {"form": form, "project": project})

    def post(self, request, pk, *args, **kwargs):
        project = get_object_or_404(Project.objects.select_related("client"), pk=pk)
        form = ProjectForm(data=request.POST, instance=project)
        if form.is_valid():
            form.save()
            messages.success(request, f"{project} is saved.")
            return redirect("clients:project", pk=project.pk)

        return TemplateResponse(request, "clients/project_form.html", {"form": form, "project": project})


@method_decorator(admin_required, name="dispatch")
class ProjectArchiveView(View):
    def post(self, request, pk, *args, **kwargs):
        project = get_object_or_404(Project, pk=pk)
        project.archive()
        messages.success(request, f"{project} is archived.")
        return redirect("clients:project", pk=project.pk)


@method_decorator(admin_required, name="dispatch")
class ProjectUnarchiveView(View):
    def post(self, request, pk, *args, **kwargs):
        project = get_object_or_404(Project, pk=pk)
        project.unarchive()
        messages.success(request, f"{project} is unarchived.")
        return redirect("clients:project", pk=project.pk)
