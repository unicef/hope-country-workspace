from typing import Any, Final

from admin_extra_buttons.api import button, choice, view
from admin_extra_buttons.buttons import ChoiceButton
from django import forms
from django.conf import settings
from django.contrib import messages
from django.contrib.admin import display, register
from django.db.models import Field, QuerySet
from django.http import FileResponse, Http404, HttpRequest, HttpResponse, HttpResponseRedirect
from django.core.exceptions import PermissionDenied
from django.shortcuts import render
from django.urls import path, reverse
from django.utils.translation import gettext as _
from django.utils.html import format_html_join
from django.utils.text import slugify
from strategy_field.utils import fqn

from country_workspace.contrib.dedup_engine import make_dedup_client
from country_workspace.rdp import get_program_dedup_settings_policy
from country_workspace.exceptions import RemoteError, RemoteUnavailableError
from country_workspace.models import Household, Individual
from hope_flex_fields.models import DataChecker
from country_workspace.models.base import Validable
from country_workspace.state import state
from country_workspace.utils.import_template import NoDataCheckerError, build_import_template, get_sheet_plans
from ._import_data import ImportDataMixin
from .cleaners.bulk_update import import_household_updates, import_individual_updates
from .forms import BulkUpdateImportForm, MassDefaultsForm, DedupSettingsForm
from .program_wizard import (
    AddFieldForm,
    ProgramWizardStep1Form,
    add_custom_field,
    apply_field_edits,
    clone_checker_for_program,
    get_checker_field_rows,
    get_default_checker,
    get_scope_for_program,
    get_wizard_scopes,
)
from ..permissions import can_change_country_program, can_export_import_template, can_import_program_data
from ..models import CountryProgram
from ..options import WorkspaceModelAdmin
from ..sites import workspace
from ..templatetags.workspace_status import status_box
from ...models import AsyncJob


DEDUP_SETTINGS_FETCH_TIMEOUT: Final[tuple[int, int]] = (2, 3)
XLSX_CONTENT_TYPE: Final[str] = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


class SelectColumnsForm(forms.Form):
    columns = forms.MultipleChoiceField(choices=(), widget=forms.CheckboxSelectMultiple)
    model_core_fields = [("name", "name"), ("id", "id")]

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self.checker: "DataChecker" = kwargs.pop("checker")
        super().__init__(*args, **kwargs)
        columns: list[tuple[str, str]] = []
        checker_form_class = self.checker.get_form_class()
        for name, field in checker_form_class.base_fields.items():
            label = getattr(field, "label", "") or name
            suffix = " [file]" if isinstance(field, forms.FileField) else ""
            columns.append((f"flex_fields__{name}", f"{label} ({name}){suffix}"))
        self.fields["columns"].choices = self.model_core_fields + columns


class SelectIndividualColumnsForm(SelectColumnsForm):
    model_core_fields = [("name", "name"), ("id", "id"), ("household", "household")]


class AlienColumnsForm(forms.Form):
    new_columns = forms.MultipleChoiceField(
        required=False,
        widget=forms.SelectMultiple(),
    )

    def __init__(self, data: list[str] | None = None, existing_columns: list | None = None, **kwargs: Any) -> None:
        super().__init__(data=data, **kwargs)

        if data and "new_columns" in data:
            choices = [(v, v) for v in data.get("new_columns")]
            self.fields["new_columns"].choices = choices
        elif existing_columns:
            choices = [(v, v) for v in existing_columns]
            self.fields["new_columns"].choices = choices
            self.initial["new_columns"] = existing_columns


class ProgramForm(forms.ModelForm):
    class Meta:
        model = CountryProgram
        fields = (
            "name",
            "code",
            "status",
            "sector",
            "beneficiary_validator",
            "household_checker",
            "individual_checker",
            "household_search",
            "individual_search",
            "household_columns",
            "individual_columns",
            "alien_validation_enabled",
            "hh_alien_columns_to_ignore",
            "ind_alien_columns_to_ignore",
            "extra_fields",
            "serializer",
        )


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
        "code",
        "status_display",
        "sector",
        "name",
        "dedup_settings",
        "hh_alien_columns_to_ignore",
        "ind_alien_columns_to_ignore",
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

    def get_urls(self) -> list:
        urls = super().get_urls()
        custom = [
            path(
                "<path:object_id>/configure-checker/<str:scope_key>/",
                self.admin_site.admin_view(self.configure_checker),
                name="workspaces_countryprogram_configure_checker",
            ),
        ]
        return custom + urls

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
        extra_context = extra_context or {}
        if (obj := self.get_object(request, object_id)) and obj.beneficiary_group:
            group_label = obj.beneficiary_group.group_label or _("Household")
            member_label = obj.beneficiary_group.member_label or _("Individual")
            dynamic_labels = {
                "individual_columns": f"{member_label}",
            }
            if not obj.is_social_worker_program:
                dynamic_labels["household_columns"] = f"{group_label}"
            extra_context = {
                **extra_context,
                "dynamic_field_labels": dynamic_labels,
                "btnlabels": {
                    "individual_columns": f"{member_label}",
                    "household_columns": f"{group_label}",
                },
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

    def _configure_columns(
        self,
        request: HttpRequest,
        form_class: type[SelectColumnsForm] | type[SelectIndividualColumnsForm],
        context: dict[str, Any],
    ) -> "HttpResponse":
        program: "CountryProgram" = context["original"]
        checker: DataChecker = context["checker"]
        storage_field: str = context["storage_field"]

        initials = getattr(program, storage_field).split("\n")

        if request.method == "POST":
            form = form_class(
                request.POST,
                checker=checker,
            )
            if form.is_valid():
                columns = form.cleaned_data["columns"]
                setattr(program, storage_field, "\n".join(columns))
                program.save(update_fields=[storage_field])
                return HttpResponseRedirect(reverse("workspace:workspaces_countryprogram_change", args=[program.pk]))
        else:
            form = form_class(checker=checker, initial={"columns": initials})
        context["form"] = form

        return render(request, "workspace/program/configure_columns.html", context)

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

    def _configure_alien_fields(
        self,
        request: HttpRequest,
        form_class: type[AlienColumnsForm],
        context: dict[str, Any],
    ) -> HttpResponse:
        program: CountryProgram = context["original"]
        storage_field: str = context["storage_field"]

        if request.method == "POST":
            existing = []
            if getattr(program, storage_field):
                existing = [c.strip() for c in getattr(program, storage_field).split("\n") if c.strip()]

            remove_columns = request.POST.getlist("remove_columns")
            new_columns = [c.strip() for c in request.POST.getlist("new_columns") if c.strip()]
            existing = [c for c in existing if c not in remove_columns]

            for col in new_columns:
                if col not in existing:
                    existing.append(col)

            setattr(program, storage_field, "\n".join(existing) if existing else None)
            program.save(update_fields=[storage_field])

            return HttpResponseRedirect(reverse("workspace:workspaces_countryprogram_change", args=[program.pk]))

        existing_columns = []
        if getattr(program, storage_field):
            existing_columns = [c.strip() for c in getattr(program, storage_field).split("\n") if c.strip()]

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
        checker: "DataChecker" = context["checker"]
        model_cls = context["defaults_scope_model"]
        initial_defaults: dict[str, Any] = program.get_default_fields_for(model_cls)

        if request.method == "POST":
            selected_fields = request.POST.getlist("fields")
            form = form_class(request.POST, checker=checker)

            if form.is_valid():
                new_defaults = {name: form.cleaned_data[name] for name in selected_fields if name in form.cleaned_data}

                program.save_default_fields_for(model_cls, new_defaults)

                self.message_user(
                    request,
                    _("Default values have been updated."),
                    level=messages.SUCCESS,
                )
                return HttpResponseRedirect(reverse("workspace:workspaces_countryprogram_change", args=[program.pk]))
        else:
            selected_fields = list(initial_defaults.keys())
            form = form_class(checker=checker, initial=initial_defaults)

        context["form"] = form
        context["selected_fields"] = selected_fields
        return render(request, "workspace/program/set_defaults.html", context)

    @view(
        label=_("Configure Columns"),
        permission=can_change_country_program,
        visible=lambda btn: CountryProgramAdmin._can_configure(btn, Household, require_master_detail=True),
    )
    def household_columns(self, request: HttpRequest, pk: str) -> HttpResponse:
        """Workspace wrapper: configure highlighted/group columns via choice."""
        context = self.get_common_context(
            request,
            pk,
            title=_("Configure default Household columns"),
        )
        program: CountryProgram = context["original"]
        context["checker"] = program.household_checker
        context["storage_field"] = "household_columns"
        return self._configure_columns(request, SelectColumnsForm, context)

    @view(
        label=_("Set Defaults"),
        permission=can_change_country_program,
        visible=lambda btn: CountryProgramAdmin._can_configure(btn, Household, require_master_detail=True),
    )
    def household_defaults(self, request: HttpRequest, pk: str) -> HttpResponse:
        """Workspace wrapper: configure default values for group records via choice."""
        context = self.get_common_context(request, pk)
        program: CountryProgram = context["original"]
        context["checker"] = program.household_checker
        context["defaults_scope_model"] = Household
        return self._set_defaults(request, MassDefaultsForm, context)

    @view(
        label=_("Configure Alien Fields to Ignore"),
        permission=can_change_country_program,
        visible=lambda btn: CountryProgramAdmin._can_configure(btn, Household, require_master_detail=True),
    )
    def household_alien_fields_to_ignore(self, request: HttpRequest, pk: str) -> HttpResponse:
        context = self.get_common_context(
            request,
            pk,
            title=_("Configure Alien Fields to Ignore"),
        )
        program: CountryProgram = context["original"]
        context["checker"] = program.household_checker
        context["storage_field"] = "hh_alien_columns_to_ignore"
        return self._configure_alien_fields(request, AlienColumnsForm, context)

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
    def individual_columns(self, request: HttpRequest, pk: str) -> HttpResponse:
        """Workspace wrapper: configure highlighted/member columns via choice."""
        context = self.get_common_context(
            request,
            pk,
            title=_("Configure default Individual columns"),
        )
        program: CountryProgram = context["original"]
        context["checker"] = program.individual_checker
        context["storage_field"] = "individual_columns"
        return self._configure_columns(request, SelectIndividualColumnsForm, context)

    @view(
        label=_("Set Defaults"),
        permission=can_change_country_program,
        visible=lambda btn: CountryProgramAdmin._can_configure(btn, Individual),
    )
    def individual_defaults(self, request: HttpRequest, pk: str) -> HttpResponse:
        """Workspace wrapper: configure default values for member records via choice."""
        context = self.get_common_context(request, pk)
        program: CountryProgram = context["original"]
        context["checker"] = program.individual_checker
        context["defaults_scope_model"] = Individual
        return self._set_defaults(request, MassDefaultsForm, context)

    @view(
        label=_("Configure Alien Fields to Ignore"),
        permission=can_change_country_program,
        visible=lambda btn: CountryProgramAdmin._can_configure(btn, Individual),
    )
    def individual_alien_fields_to_ignore(self, request: HttpRequest, pk: str) -> HttpResponse:
        context = self.get_common_context(
            request,
            pk,
            title=_("Configure Alien Fields to Ignore"),
        )
        program: CountryProgram = context["original"]
        context["checker"] = program.individual_checker
        context["storage_field"] = "ind_alien_columns_to_ignore"
        return self._configure_alien_fields(request, AlienColumnsForm, context)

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

    @staticmethod
    def _program_has_data(program: CountryProgram) -> bool:
        return program.households.exists() or program.individuals.exists()

    @button(
        label=_("Configure programme"),
        permission=can_change_country_program,
        enabled=lambda btn: (
            not CountryProgramAdmin._program_has_data(btn.original) if getattr(btn, "original", None) else False
        ),
        html_attrs={
            "title": _("Configure programme settings and datacheckers. Available only when the programme has no data.")
        },
    )
    def configure_program(self, request: HttpRequest, pk: str) -> HttpResponse:
        context = self.get_common_context(request, pk, title=_("Configure programme"))
        program: CountryProgram = context["original"]
        if self._program_has_data(program):
            self.message_user(
                request,
                _("Cannot configure a programme that already has data."),
                messages.ERROR,
            )
            return HttpResponseRedirect(reverse("workspace:workspaces_countryprogram_change", args=[program.pk]))
        scopes = get_wizard_scopes(program)
        if request.method == "POST":
            form = ProgramWizardStep1Form(request.POST, program=program)
            if form.is_valid():
                form.save()
                if scopes:
                    url = reverse(
                        "workspace:workspaces_countryprogram_configure_checker", args=[program.pk, scopes[0].key]
                    )
                    return HttpResponseRedirect(url)
                self.message_user(request, _("Programme configured."), messages.SUCCESS)
                return HttpResponseRedirect(reverse("workspace:workspaces_countryprogram_change", args=[program.pk]))
        else:
            form = ProgramWizardStep1Form(program=program)
        context["form"] = form
        context["scopes"] = scopes
        return render(request, "workspace/program/configure_wizard.html", context)

    def _get_or_clone_checker(self, *, program: CountryProgram, scope: Any, template: DataChecker) -> DataChecker:
        current = getattr(program, scope.checker_attr)
        if current and current.pk == template.pk:
            # never modify template; clone it
            cloned = clone_checker_for_program(program=program, scope=scope, source=template)
            setattr(program, scope.checker_attr, cloned)
            program.save(update_fields=[scope.checker_attr])
            return cloned
        if current is None:
            cloned = clone_checker_for_program(program=program, scope=scope, source=template)
            setattr(program, scope.checker_attr, cloned)
            program.save(update_fields=[scope.checker_attr])
            return cloned
        # existing program-specific checker: reuse
        return current

    def _clone_and_assign_checker(
        self, *, program: CountryProgram, scope: Any, template: DataChecker, selected_fields: list[str] | None = None
    ) -> DataChecker:
        cloned = clone_checker_for_program(
            program=program, scope=scope, source=template, selected_fields=selected_fields
        )
        setattr(program, scope.checker_attr, cloned)
        program.save(update_fields=[scope.checker_attr])
        return cloned

    def configure_checker(self, request: HttpRequest, object_id: str, scope_key: str) -> HttpResponse:  # noqa: C901, PLR0912, PLR0915
        if not can_change_country_program(request, getattr(self, "model", CountryProgram)):
            raise PermissionDenied
        context = self.get_common_context(request, object_id, title=_("Configure checker"))
        program: CountryProgram = context["original"]
        try:
            scope = get_scope_for_program(program, scope_key)
        except ValueError as exc:
            raise Http404(str(exc)) from exc
        scopes = get_wizard_scopes(program)
        scope_index = [s.key for s in scopes].index(scope.key)
        checker = getattr(program, scope.checker_attr)

        try:
            template = get_default_checker(scope)
        except ValueError:
            template = None

        # If program has no own checker, show the configured default as source and
        # clone only selected fields on save. If program points at the shared template,
        # do not mutate it: show it as baseline but clone on first save.
        must_clone_on_save = False
        if not checker:
            is_new = True
            source_checker = template
        elif template and checker.pk == template.pk:
            is_new = False
            must_clone_on_save = True
            source_checker = checker
        else:
            is_new = False
            source_checker = checker

        if not source_checker:
            self.message_user(
                request,
                _("Default DataChecker is not configured for %(scope)s.") % {"scope": scope.label},
                messages.ERROR,
            )
            return HttpResponseRedirect(reverse("workspace:workspaces_countryprogram_change", args=[program.pk]))

        add_field_form = AddFieldForm(prefix="add")
        if request.method == "POST":
            action = request.POST.get("_action", "save")
            selected_columns = [c for c in request.POST.getlist("columns") if c]

            if action == "add_field":
                add_field_form = AddFieldForm(request.POST, prefix="add")
                if add_field_form.is_valid():
                    try:
                        if not checker or must_clone_on_save:
                            checker = self._clone_and_assign_checker(
                                program=program, scope=scope, template=source_checker, selected_fields=selected_columns
                            )
                            must_clone_on_save = False
                            source_checker = checker

                        # Persist current table edits before adding the new field.
                        rename_map = apply_field_edits(checker=checker, post_data=request.POST)
                        selected_columns = [rename_map.get(c, c) for c in selected_columns]
                        selected_defaults = [rename_map.get(c, c) for c in request.POST.getlist("default_fields")]
                        post = request.POST.copy()
                        for old_name, new_name in rename_map.items():
                            old_key = f"def-{old_name}"
                            if old_key in post and f"def-{new_name}" not in post:
                                post[f"def-{new_name}"] = post.get(old_key)
                        defaults_form = MassDefaultsForm(post, checker=checker, prefix="def")
                        if defaults_form.is_valid():
                            selected = set(selected_columns)
                            defaults = {
                                name: defaults_form.cleaned_data[name]
                                for name in selected_defaults
                                if name in defaults_form.cleaned_data and name in selected
                            }
                            model_cls = Household if scope.key == "household" else Individual
                            program.save_default_fields_for(model_cls, defaults)
                        setattr(program, scope.columns_attr, "\n".join(selected_columns))
                        program.save(update_fields=[scope.columns_attr])

                        new_field = add_custom_field(
                            checker=checker,
                            name=add_field_form.cleaned_data["name"],
                            label=add_field_form.cleaned_data.get("label") or "",
                            field_type=add_field_form.cleaned_data["field_type"],
                            required=bool(add_field_form.cleaned_data.get("required")),
                        )
                        # make newly added field visible by default
                        cols = [c for c in (getattr(program, scope.columns_attr) or "").split("\n") if c.strip()]
                        if new_field.name not in cols:
                            cols.append(new_field.name)
                            setattr(program, scope.columns_attr, "\n".join(cols))
                            program.save(update_fields=[scope.columns_attr])
                        self.message_user(request, _("Field added to datachecker."), messages.SUCCESS)
                    except Exception as exc:  # noqa: BLE001
                        self.message_user(request, _("Could not add field: %s") % exc, messages.ERROR)
                return HttpResponseRedirect(
                    reverse("workspace:workspaces_countryprogram_configure_checker", args=[program.pk, scope.key])
                )

            # save
            if not checker or must_clone_on_save:
                checker = self._clone_and_assign_checker(
                    program=program, scope=scope, template=source_checker, selected_fields=selected_columns
                )
                source_checker = checker
                must_clone_on_save = False

            rename_map = apply_field_edits(checker=checker, post_data=request.POST)
            selected_columns = [rename_map.get(c, c) for c in selected_columns]
            selected_defaults = [rename_map.get(c, c) for c in request.POST.getlist("default_fields")]

            post = request.POST.copy()
            # remap prefixed default form keys after renames (e.g. def-old_name -> def-new_name)
            for old_name, new_name in rename_map.items():
                old_key = f"def-{old_name}"
                if old_key in post and f"def-{new_name}" not in post:
                    post[f"def-{new_name}"] = post.get(old_key)

            defaults_form = MassDefaultsForm(post, checker=checker, prefix="def")
            if defaults_form.is_valid():
                selected = set(selected_columns)
                defaults = {
                    name: defaults_form.cleaned_data[name]
                    for name in selected_defaults
                    if name in defaults_form.cleaned_data and name in selected
                }
            else:
                context.update(
                    self._checker_context(
                        program=program,
                        scope=scope,
                        scopes=scopes,
                        scope_index=scope_index,
                        checker=checker,
                        defaults_form=defaults_form,
                        add_field_form=add_field_form,
                        selected_columns=selected_columns,
                        selected_defaults=selected_defaults,
                        is_new=is_new,
                    )
                )
                return render(request, "workspace/program/configure_checker.html", context)

            setattr(program, scope.columns_attr, "\n".join(selected_columns))
            model_cls = Household if scope.key == "household" else Individual
            program.save_default_fields_for(model_cls, defaults)
            program.save(update_fields=[scope.columns_attr])

            if "_next" in request.POST and scope_index + 1 < len(scopes):
                next_scope = scopes[scope_index + 1]
                return HttpResponseRedirect(
                    reverse("workspace:workspaces_countryprogram_configure_checker", args=[program.pk, next_scope.key])
                )
            self.message_user(request, _("Programme configuration saved."), messages.SUCCESS)
            return HttpResponseRedirect(reverse("workspace:workspaces_countryprogram_change", args=[program.pk]))

        # GET
        model_cls = Household if scope.key == "household" else Individual
        defaults_initial = (
            program.get_default_fields_for(model_cls) if (checker and not is_new) or must_clone_on_save else {}
        )
        # when editing an existing assigned checker (including template-assigned), show saved defaults/columns
        if checker and not is_new:
            defaults_initial = program.get_default_fields_for(model_cls)
        defaults_form = MassDefaultsForm(checker=source_checker, initial=defaults_initial, prefix="def")
        context.update(
            self._checker_context(
                program=program,
                scope=scope,
                scopes=scopes,
                scope_index=scope_index,
                checker=source_checker,
                defaults_form=defaults_form,
                add_field_form=add_field_form,
                selected_columns=None,
                selected_defaults=list(defaults_initial.keys()),
                is_new=is_new,
            )
        )
        return render(request, "workspace/program/configure_checker.html", context)

    def _checker_context(  # noqa: PLR0913
        self,
        *,
        program: CountryProgram,
        scope: Any,
        scopes: list,
        scope_index: int,
        checker: DataChecker,
        defaults_form: MassDefaultsForm | None,
        add_field_form: AddFieldForm,
        selected_columns: list[str] | None,
        selected_defaults: list[str],
        is_new: bool = False,
    ) -> dict[str, Any]:
        field_rows = get_checker_field_rows(checker) if checker else []
        if selected_columns is None:
            if is_new:
                # New checker: nothing preselected; user picks which fields to clone/show.
                selected_columns = []
            else:
                selected_columns = [c for c in (getattr(program, scope.columns_attr) or "").split("\n") if c.strip()]
                if not selected_columns and field_rows:
                    selected_columns = [r["name"] for r in field_rows]

        # Preserve saved display order: selected columns first (in saved order), then remaining fields.
        row_by_name = {r["name"]: r for r in field_rows}
        ordered_rows: list[dict[str, Any]] = []
        seen: set[str] = set()
        for name in selected_columns:
            row = row_by_name.get(name)
            if row:
                ordered_rows.append(row)
                seen.add(name)
        ordered_rows.extend(row for row in field_rows if row["name"] not in seen)
        field_rows = ordered_rows

        for row in field_rows:
            row["default_field"] = (
                defaults_form[row["name"]] if defaults_form and row["name"] in defaults_form.fields else None
            )
        return {
            "scope": scope,
            "scopes": scopes,
            "scope_index": scope_index,
            "checker": checker,
            "field_rows": field_rows,
            "selected_columns": selected_columns,
            "selected_defaults": selected_defaults,
            "form": defaults_form,
            "add_field_form": add_field_form,
            "is_new": is_new,
        }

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
