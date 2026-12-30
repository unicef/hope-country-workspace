import json
from contextlib import nullcontext
from functools import partial
from typing import Any, Final, cast

from admin_extra_buttons.api import button, choice, view
from admin_extra_buttons.buttons import ChoiceButton
from django import forms
from django.conf import settings
from django.contrib import messages
from django.contrib.admin import display, register
from django.contrib.admin.utils import unquote
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Field, QuerySet
from django.http import FileResponse, Http404, HttpRequest, HttpResponse, HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.utils.translation import gettext as _
from django.utils.html import format_html_join
from django.utils.text import slugify
from strategy_field.utils import fqn

from country_workspace.contrib.dedup_engine import make_dedup_client
from country_workspace.exceptions import RemoteError, RemoteUnavailableError
from country_workspace.models import AsyncJob, Household, Individual, User
from country_workspace.models.base import Validable
from country_workspace.rdp import get_program_dedup_settings_policy
from country_workspace.state import state
from country_workspace.utils.import_template import NoDataCheckerError, build_import_template, get_sheet_plans
from country_workspace.utils.json import stable_json
from country_workspace.workspaces.forms import get_available_programs
from country_workspace.workspaces.models import CountryProgram
from country_workspace.workspaces.options import WorkspaceModelAdmin
from country_workspace.workspaces.permissions import (
    can_change_country_program,
    can_export_import_template,
    can_import_program_data,
)
from country_workspace.workspaces.sites import workspace
from country_workspace.workspaces.templatetags.workspace_status import status_box

from .._import_data import ImportDataMixin
from ..cleaners.bulk_update import import_household_updates, import_individual_updates
from ..forms import BulkUpdateImportForm
from .forms import (
    AlienColumnsForm,
    DedupSettingsForm,
    MassDefaultsForm,
    ProgramForm,
    SelectColumnsForm,
    SelectIndividualColumnsForm,
)
from .policy import ChangeKind, ProgramConfigurationPolicy, can_configure_program
from .wizard import wizard_step

DEDUP_SETTINGS_FETCH_TIMEOUT: Final[tuple[int, int]] = (2, 3)
XLSX_CONTENT_TYPE: Final[str] = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


@register(CountryProgram, site=workspace)
class CountryProgramAdmin(ImportDataMixin, WorkspaceModelAdmin):
    list_display = (
        "name",
        "sector",
        "status_display",
    )
    search_fields = ("name",)
    list_filter = ("status", "sector")
    exclude = ("country_office",)
    default_url_filters = {"status__exact": CountryProgram.ACTIVE}
    readonly_fields = (
        "individual_columns",
        "household_columns",
        "hh_alien_columns_to_ignore",
        "ind_alien_columns_to_ignore",
        "code",
        "status_display",
        "sector",
        "name",
        "dedup_settings",
    )
    form = ProgramForm
    ordering = ("name",)

    @property
    def media(self) -> forms.Media:
        extra = "" if settings.DEBUG else ".min"
        base = super().media
        return base + forms.Media(
            js=[
                "workspace/js/program%s.js" % extra,
            ],
            css={},
        )

    def get_queryset(self, request: HttpRequest) -> QuerySet[CountryProgram]:
        return CountryProgram.objects.filter(country_office=state.tenant, enabled=True)

    def _lock_program(self, request: HttpRequest, program: CountryProgram) -> None:
        try:
            program.refresh_from_db(from_queryset=self.get_queryset(request).select_for_update())
        except CountryProgram.DoesNotExist as exc:
            raise Http404 from exc

    def _check_program_version(self, request: HttpRequest, program: CountryProgram) -> HttpResponseRedirect | None:
        if request.POST.get("_program_version") == str(program.version):
            return None
        self.message_user(
            request,
            _("This form is out of date. Your changes were not saved. Review the current settings and try again."),
            messages.WARNING,
        )
        return HttpResponseRedirect(request.path)

    def save_model(self, request: HttpRequest, obj: CountryProgram, form: ProgramForm, change: bool) -> None:
        if form.changed_data:
            obj.save(update_fields=[*form.changed_data, "version", "last_modified"])

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_delete_permission(self, request: HttpRequest, obj: CountryProgram | None = None) -> bool:
        return False

    @display(description=_("Status"), ordering="status")
    def status_display(self, obj: CountryProgram) -> str:
        return status_box(obj.status, obj.get_status_display())

    def get_fieldsets(
        self, request: HttpRequest, obj: CountryProgram | None = None
    ) -> list[tuple[str | None, dict[str, Any]]]:
        fieldsets = [
            (
                None,
                {
                    "fields": (
                        ("name", "code"),
                        ("status_display", "sector"),
                    ),
                },
            ),
            (
                _("Validators"),
                {
                    "fields": (
                        "beneficiary_validator",
                        "alien_validation_enabled",
                        ("household_checker", "individual_checker"),
                    )
                },
            ),
            (
                _("Columns"),
                {
                    "fields": (
                        "household_columns",
                        "individual_columns",
                    ),
                },
            ),
            (
                _("Alien Columns to Ignore"),
                {
                    "fields": (
                        "hh_alien_columns_to_ignore",
                        "ind_alien_columns_to_ignore",
                    ),
                },
            ),
            (
                _("Serializer"),
                {
                    "fields": ("serializer",),
                },
            ),
        ]
        if obj and obj.biometric_deduplication_enabled:
            fieldsets.append(
                (
                    _("Deduplication Configuration"),
                    {"fields": ("dedup_settings",)},
                )
            )
        if obj and obj.is_social_worker_program:
            fieldsets[1][1]["fields"] = ("beneficiary_validator", "alien_validation_enabled", "individual_checker")
            fieldsets[2][1]["fields"] = ("individual_columns",)

        return fieldsets

    def _get_dedup_settings(self, program: CountryProgram) -> dict[str, Any]:
        with make_dedup_client(group_reference_id=program.unicef_id, max_retries=0) as client:
            return client.get_deduplication_set_group_config(timeout=DEDUP_SETTINGS_FETCH_TIMEOUT)

    @display(description=_("Settings"))
    def dedup_settings(self, obj: CountryProgram) -> str:
        if not obj.biometric_deduplication_enabled:
            return "-"

        try:
            settings = self._get_dedup_settings(obj)
        except (RemoteError, RemoteUnavailableError):
            return "N/A"

        if not settings:
            return "-"

        return format_html_join(
            "\n",
            "<div style='display:grid; grid-template-columns:max-content 1fr; column-gap:10px'>"
            "<span style='white-space:nowrap'>{}:</span>"
            "<span>{}</span>"
            "</div>",
            ((key, value) for key, value in settings.items()),
        )

    def formfield_for_dbfield(self, db_field: Field, request: HttpRequest, **kwargs: Any) -> Field | None:
        field = super().formfield_for_dbfield(db_field, request, **kwargs)
        object_id = request.resolver_match.kwargs.get("object_id")

        if not (object_id and field):
            return field
        obj = self.get_object(request, object_id)
        if not (obj and obj.beneficiary_group):
            return field

        bg = obj.beneficiary_group
        match db_field.name.split("_"):
            case ["household", suffix] if not obj.is_social_worker_program:
                label_prefix = bg.group_label or _("Household")
                field.label = f"{label_prefix} {suffix}"
            case ["individual", suffix]:
                label_prefix = bg.member_label or _("Individual")
                field.label = f"{label_prefix} {suffix}"
            case _:
                ...

        return field

    def change_view(
        self, request: HttpRequest, object_id: str, form_url: str = "", extra_context: dict[str, Any] | None = None
    ) -> HttpResponse:
        extra_context = {
            **(extra_context or {}),
            "modeladmin": self,
            "modeladmin_name": self.__class__.__name__,
        }
        return super().change_view(request, object_id, form_url, extra_context)

    def changelist_view(self, request: HttpRequest, extra_context: dict[str, Any] | None = None) -> HttpResponse:
        url = reverse("workspace:workspaces_countryprogram_change", args=[state.program.pk])
        return HttpResponseRedirect(url)

    def changeform_view(
        self,
        request: "HttpRequest",
        object_id: str | None = None,
        form_url: str = "",
        extra_context: dict[str, Any] | None = None,
    ) -> HttpResponse:
        obj = self.get_object(request, unquote(object_id)) if object_id else None
        is_post = request.method == "POST"
        with transaction.atomic() if is_post else nullcontext():
            if is_post and obj is not None:
                if not self.has_change_permission(request, obj):
                    raise PermissionDenied
                self._lock_program(request, obj)
                program_type = "social" if obj.is_social_worker_program else "household"
                if request.POST.get("_program_type") != program_type:
                    self.message_user(
                        request,
                        _("The programme type is missing or has changed. Review the current settings and try again."),
                        messages.WARNING,
                    )
                    return HttpResponseRedirect(self.get_change_url(request, obj))
                if response := self._check_program_version(request, obj):
                    return response

            if obj and obj.beneficiary_group:
                labels = {
                    "individual_columns": obj.beneficiary_group.member_label or _("Individual"),
                    "household_columns": obj.beneficiary_group.group_label or _("Household"),
                }
                extra_context = {
                    **(extra_context or {}),
                    "dynamic_field_labels": {"individual_columns": labels["individual_columns"]}
                    if obj.is_social_worker_program
                    else labels,
                    "btnlabels": labels,
                }
            return super().changeform_view(request, object_id, form_url, extra_context=extra_context)

    @staticmethod
    def _can_configure(
        button: ChoiceButton,
        model: type[Validable],
        require_master_detail: bool = False,
    ) -> bool:
        if not (program := button.context.get("original")):
            return False
        if not getattr(program, "beneficiary_group", None) or (
            require_master_detail and program.is_social_worker_program
        ):
            return False
        return program.get_checker_for(model) is not None

    def _configuration_context(
        self, request: HttpRequest, pk: str, model: type[Validable], **kwargs: Any
    ) -> dict[str, Any]:
        context = self.get_common_context(request, pk, **kwargs)
        program: CountryProgram = context["original"]
        if not program:
            raise Http404
        if request.method == "POST":
            self._lock_program(request, program)
        context["checker"] = program.get_checker_for(model)
        if context["checker"] is None:
            raise Http404
        return context

    def _can_save(self, request: HttpRequest, program: CountryProgram, kind: ChangeKind) -> bool:
        check = ProgramConfigurationPolicy(program).check({kind})
        if not check.allowed:
            self.message_user(request, check.reason or _("Action is not allowed."), messages.ERROR)
        return check.allowed

    def _configure_columns(
        self,
        request: HttpRequest,
        form_class: type[SelectColumnsForm] | type[SelectIndividualColumnsForm],
        context: dict[str, Any],
    ) -> "HttpResponse":
        program: "CountryProgram" = context["original"]
        checker = context["checker"]
        storage_field: str = context["storage_field"]

        initials = getattr(program, storage_field).split("\n")

        if request.method == "POST":
            if response := self._check_program_version(request, program):
                return response
            form = form_class(
                request.POST,
                checker=checker,
            )
            if form.is_valid():
                columns = "\n".join(form.cleaned_data["columns"])
                if columns != getattr(program, storage_field) and self._can_save(request, program, ChangeKind.COLUMNS):
                    setattr(program, storage_field, columns)
                    program.save(update_fields=[storage_field, "version", "last_modified"])
                return HttpResponseRedirect(reverse("workspace:workspaces_countryprogram_change", args=[program.pk]))
        else:
            form = form_class(checker=checker, initial={"columns": initials})
        context["form"] = form

        return render(request, "workspace/program/configure_columns.html", context)

    def _configure_alien_fields(
        self,
        request: HttpRequest,
        form_class: type[AlienColumnsForm],
        context: dict[str, Any],
    ) -> "HttpResponse":
        program: "CountryProgram" = context["original"]
        storage_field: str = context["storage_field"]

        raw = getattr(program, storage_field) or ""
        existing_columns = [c.strip() for c in raw.splitlines() if c.strip()]

        if request.method == "POST":
            remove_columns = request.POST.getlist("remove_columns")
            new_columns = [c.strip() for c in request.POST.getlist("new_columns") if c.strip()]
            existing = [c for c in existing_columns if c not in remove_columns]

            for col in new_columns:
                if col not in existing:
                    existing.append(col)

            if existing != existing_columns and self._can_save(request, program, ChangeKind.FIELD_SETTINGS):
                setattr(program, storage_field, "\n".join(existing) or None)
                program.save(update_fields=[storage_field])

            return HttpResponseRedirect(reverse("workspace:workspaces_countryprogram_change", args=[program.pk]))

        form = form_class(existing_columns=existing_columns)
        context["form"] = form

        return render(request, "workspace/program/alien_fields.html", context)

    def _set_defaults(
        self,
        request: HttpRequest,
        form_class: type[MassDefaultsForm],
        context: dict[str, Any],
    ) -> HttpResponse:
        program: CountryProgram = context["original"]
        checker = context["checker"]
        model_cls = context["defaults_scope_model"]
        initial_defaults: dict[str, Any] = program.get_default_fields_for(model_cls)

        if request.method == "POST":
            if response := self._check_program_version(request, program):
                return response
            selected_fields = request.POST.getlist("fields")
            form = form_class(request.POST, checker=checker)

            if form.is_valid():
                new_defaults = {name: form.cleaned_data[name] for name in selected_fields if name in form.cleaned_data}
                try:
                    encoded = stable_json(new_defaults)
                    changed = encoded != stable_json(initial_defaults)
                except (TypeError, ValueError):
                    self.message_user(request, _("The selected defaults must be valid JSON values."), messages.ERROR)
                else:
                    if changed and self._can_save(request, program, ChangeKind.FIELD_SETTINGS):
                        program.save_default_fields_for(model_cls, json.loads(encoded))
                        self.message_user(request, _("Default values have been updated."), level=messages.SUCCESS)
                    return HttpResponseRedirect(program.get_change_url())
        else:
            selected_fields = list(initial_defaults.keys())
            form = form_class(checker=checker, initial=initial_defaults)

        context["form"] = form
        context["selected_fields"] = selected_fields
        return render(request, "workspace/program/set_defaults.html", context)

    @button(
        label=_("Configure Programme"),
        permission=can_configure_program,
        decorators=[partial(workspace.admin_view, cacheable=False)],
        pattern="<int:pk>/setup_wizard/",
    )
    def setup_wizard(self, request: HttpRequest, pk: int | str) -> HttpResponse:
        context = self.get_common_context(request, str(pk), title=_("Configure Programme"))
        program = context["original"]
        if not program or program.pk != int(pk) or not state.tenant:
            raise Http404
        if not get_available_programs(state.tenant, cast("User", request.user)).filter(pk=pk).exists():
            raise Http404
        return wizard_step(request, context)

    @view(
        label=_("Configure Columns"),
        permission=can_change_country_program,
        visible=lambda btn: CountryProgramAdmin._can_configure(btn, Household, require_master_detail=True),
    )
    @transaction.atomic
    def household_columns(self, request: HttpRequest, pk: str) -> HttpResponse:
        """Workspace wrapper: configure highlighted/group columns via choice."""
        context = self._configuration_context(
            request,
            pk,
            Household,
            title=_("Configure default Household columns"),
        )
        context["storage_field"] = "household_columns"
        return self._configure_columns(request, SelectColumnsForm, context)

    @view(
        label=_("Configure Alien Fields to Ignore"),
        permission=can_change_country_program,
        visible=lambda btn: CountryProgramAdmin._can_configure(btn, Household, require_master_detail=True),
    )
    @transaction.atomic
    def household_alien_fields_to_ignore(self, request: HttpRequest, pk: str) -> HttpResponse:
        context = self._configuration_context(
            request,
            pk,
            Household,
            title=_("Configure Alien Fields to Ignore"),
        )
        context["storage_field"] = "hh_alien_columns_to_ignore"
        return self._configure_alien_fields(request, AlienColumnsForm, context)

    @view(
        label=_("Configure Alien Fields to Ignore"),
        permission=can_change_country_program,
        visible=lambda btn: CountryProgramAdmin._can_configure(btn, Individual, require_master_detail=True),
    )
    @transaction.atomic
    def individual_alien_fields_to_ignore(self, request: HttpRequest, pk: str) -> HttpResponse:
        context = self._configuration_context(
            request,
            pk,
            Individual,
            title=_("Configure Alien Fields to Ignore"),
        )
        context["storage_field"] = "ind_alien_columns_to_ignore"
        return self._configure_alien_fields(request, AlienColumnsForm, context)

    @view(
        label=_("Set Defaults"),
        permission=can_change_country_program,
        visible=lambda btn: CountryProgramAdmin._can_configure(btn, Household, require_master_detail=True),
    )
    @transaction.atomic
    def household_defaults(self, request: HttpRequest, pk: str) -> HttpResponse:
        """Workspace wrapper: configure default values for group records via choice."""
        context = self._configuration_context(request, pk, Household)
        context["defaults_scope_model"] = Household
        return self._set_defaults(request, MassDefaultsForm, context)

    @choice(
        label=_("Household Columns"),
        change_form=True,
        change_list=False,
        visible=lambda btn: CountryProgramAdmin._can_configure(btn, Household, require_master_detail=True),
    )
    def household_group(self, button: ChoiceButton) -> None:
        """Group-level choice for group_label: Columns + Defaults."""
        button.choices = [
            self.household_columns,
            self.household_defaults,
            self.household_alien_fields_to_ignore,
        ]

    @view(
        label=_("Configure Columns"),
        permission=can_change_country_program,
        visible=lambda btn: CountryProgramAdmin._can_configure(btn, Individual),
    )
    @transaction.atomic
    def individual_columns(self, request: HttpRequest, pk: str) -> HttpResponse:
        """Workspace wrapper: configure highlighted/member columns via choice."""
        context = self._configuration_context(
            request,
            pk,
            Individual,
            title=_("Configure default Individual columns"),
        )
        context["storage_field"] = "individual_columns"
        return self._configure_columns(request, SelectIndividualColumnsForm, context)

    @view(
        label=_("Set Defaults"),
        permission=can_change_country_program,
        visible=lambda btn: CountryProgramAdmin._can_configure(btn, Individual),
    )
    @transaction.atomic
    def individual_defaults(self, request: HttpRequest, pk: str) -> HttpResponse:
        """Workspace wrapper: configure default values for member records via choice."""
        context = self._configuration_context(request, pk, Individual)
        context["defaults_scope_model"] = Individual
        return self._set_defaults(request, MassDefaultsForm, context)

    @choice(
        label=_("Individual Columns"),
        change_form=True,
        change_list=False,
        visible=lambda btn: CountryProgramAdmin._can_configure(btn, Individual),
    )
    def individual_group(self, button: ChoiceButton) -> None:
        """Group-level choice for member_label: Columns + Defaults."""
        button.choices = [
            self.individual_columns,
            self.individual_defaults,
            self.individual_alien_fields_to_ignore,
        ]

    @button(
        label=_("Update Records"),
        permission=can_import_program_data,
        html_attrs={"title": "Allow to updated records previously exported."},
    )
    def import_file_updates(self, request: HttpRequest, pk: str) -> "HttpResponse":
        context = self.get_common_context(request, pk, title="Bulk update records via .xlsx import")
        program: "CountryProgram" = context["original"]
        context["selected_program"] = context["original"]
        function_map = {"hh": fqn(import_household_updates), "ind": fqn(import_individual_updates)}
        if request.method == "POST":
            form = BulkUpdateImportForm(request.POST, request.FILES, program=program)
            if form.is_valid():
                job = AsyncJob.objects.create(
                    description=form.cleaned_data["description"] or context["title"],
                    program=program,
                    owner=request.user,
                    type=AsyncJob.JobType.TASK,
                    action=function_map[form.cleaned_data["target"]],
                    batch=None,
                    file=request.FILES["file"],
                    config={},
                )
                job.queue()
                self.message_user(request, _("Import scheduled"), messages.SUCCESS)
                return HttpResponseRedirect(reverse("workspace:workspaces_countryasyncjob_changelist"))

        else:
            form = BulkUpdateImportForm(program=program)
        context["form"] = form
        return render(request, "workspace/actions/bulk_update_import.html", context)

    @button(
        label=_("Update Dedup Settings"),
        permission=can_change_country_program,
        visible=lambda btn: bool(
            (program := btn.context.get("original"))
            and get_program_dedup_settings_policy(program).is_update_dedup_settings_visible()
        ),
        enabled=lambda btn: bool(
            (program := btn.context.get("original"))
            and get_program_dedup_settings_policy(program).update_dedup_settings_check().allowed
        ),
        html_attrs={"title": "Update Deduplication settings on DedupEngine."},
    )
    def update_dedup_settings(self, request: HttpRequest, pk: str) -> HttpResponse:
        context = self.get_common_context(request, pk, title=_("Update Deduplication Settings"))
        program: CountryProgram = context["original"]
        change_url = reverse("workspace:workspaces_countryprogram_change", args=[program.pk])

        def deny_if_not_allowed() -> HttpResponseRedirect | None:
            check = get_program_dedup_settings_policy(program).update_dedup_settings_check()
            if check.allowed:
                return None
            self.message_user(request, check.reason or _("Action is not allowed."), messages.ERROR)
            return HttpResponseRedirect(change_url)

        if response := deny_if_not_allowed():
            return response

        try:
            settings = self._get_dedup_settings(program)
        except (RemoteError, RemoteUnavailableError) as exc:
            self.message_user(
                request,
                _("Failed to fetch Deduplication settings from DedupEngine. %(error)s") % {"error": str(exc)},
                messages.ERROR,
            )
            return HttpResponseRedirect(change_url)

        form = DedupSettingsForm(request.POST or None, settings=settings)
        if request.method == "POST" and form.is_valid():
            if response := deny_if_not_allowed():
                return response

            try:
                with make_dedup_client(group_reference_id=program.unicef_id) as client:
                    client.post_deduplication_set_group_config(payload=form.get_payload())
            except (RemoteError, RemoteUnavailableError) as exc:
                self.message_user(
                    request,
                    _("Failed to update Deduplication settings on DedupEngine. %(error)s") % {"error": str(exc)},
                    messages.ERROR,
                )
            else:
                self.message_user(request, _("Deduplication settings have been updated."), messages.SUCCESS)
                return HttpResponseRedirect(change_url)

        context["form"] = form
        return render(request, "workspace/program/dedup_settings.html", context)

    @button(
        label=_("Import Data"),
        permission=can_import_program_data,
        html_attrs={"title": "Import Data using XLS/RDI, Kobo or Aurora.", "class": "primary"},
    )
    def import_data(self, request: HttpRequest, pk: str) -> "HttpResponse":
        program: "CountryProgram" = self.get_object(request, pk)
        return self._render_import_data(request, program=program, pk=pk)

    @button(
        label=_("Export Import Template"),
        permission=can_export_import_template,
        visible=lambda btn: bool((program := btn.context.get("original")) and get_sheet_plans(program)),
        html_attrs={
            "title": "Download an .xlsx file, built from the programme's data checkers, "
            "to share with the country office and import back through Import Data."
        },
    )
    def export_import_template(self, request: HttpRequest, pk: str) -> HttpResponse:
        program: CountryProgram | None = self.get_object(request, pk)
        if program is None:
            raise Http404

        try:
            template = build_import_template(program)
        except NoDataCheckerError:
            self.message_user(
                request,
                _("Select the data checkers required by the programme to export an import template."),
                messages.ERROR,
            )
            return HttpResponseRedirect(reverse("workspace:workspaces_countryprogram_change", args=[program.pk]))

        return FileResponse(
            template,
            as_attachment=True,
            filename=f"{slugify(program.name) or 'programme'}_import_template.xlsx",
            content_type=XLSX_CONTENT_TYPE,
        )
