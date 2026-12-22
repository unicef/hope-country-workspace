from functools import partial
from typing import TYPE_CHECKING, Any, cast
from urllib.parse import urlencode
from uuid import uuid4

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.http import HttpRequest, HttpResponse, HttpResponseBadRequest, HttpResponseRedirect
from django.shortcuts import redirect, render
from django.utils.translation import gettext as _

from country_workspace.models.program import BeneficiaryScope

from .draft import ProgramConfigurationDraft, edit_draft, new_draft, reset_step
from .forms import BeneficiaryForm, ProgramSettingsForm
from .policy import can_configure_program
from .review import review_context
from .save import prepare_review, save_configuration

if TYPE_CHECKING:
    from country_workspace.models import User


def _targets(request: HttpRequest, step: str, social: bool) -> dict[str, str]:
    if step == "review":
        targets = {"settings": "", "individual": "individual", "save": ""}
        if not social:
            targets["household"] = "household"
        return targets
    steps = ("", "individual") if social else ("", "household", "individual")
    if step not in steps:
        return {}
    index = steps.index(step)
    targets = {"review": "review"}
    if index:
        targets["back"] = steps[index - 1]
    if index + 1 < len(steps):
        targets["next"] = steps[index + 1]
    if step and request.method == "POST":
        targets["reset_step"] = step
        if "default" in request.GET:
            targets.update(apply_defaults=step, cancel_defaults=step)
        else:
            targets.update(edit_defaults=step, add_field=step)
            action = request.POST.get("action", "")
            if action.startswith("remove_field:") or (
                step == "individual" and action.startswith(("documents:", "accounts:"))
            ):
                targets[action] = step
    return targets


def _advance(request: HttpRequest, key: str, form: BeneficiaryForm | ProgramSettingsForm, target: str) -> HttpResponse:
    request.session[key] = form.draft
    if isinstance(form, BeneficiaryForm):
        for warning in form.alien_warnings(changes_only=True):
            messages.warning(request, warning)
        if request.POST.get("action") == "edit_defaults":
            query = urlencode({"step": target, "default": form.selected}, doseq=True)
            return HttpResponseRedirect(f"{request.path}?{query}#defaults")
        if form.group:
            group = form.group.prefix
            return HttpResponseRedirect(f"{request.path}?step={target}&group={group}#{group}")
    return HttpResponseRedirect(f"{request.path}?step={target}" if target else request.path)


def wizard_step(request: HttpRequest, context: dict[str, Any]) -> HttpResponse:
    program = context["original"]
    key = f"programme_setup:{program.pk}"
    draft: ProgramConfigurationDraft | None = request.session.get(key)
    step = request.GET.get("step", "")
    targets = _targets(request, step, program.is_social_worker_program)
    if not targets:
        stale = step == "household" and draft and step in draft["checksums"]
        return HttpResponseRedirect(request.path) if stale else HttpResponseBadRequest()

    if request.method == "POST":
        if not draft or not _current_form(request, draft, step):
            messages.warning(request, _("This form is out of date. Reopen the wizard."))
            return HttpResponseRedirect(request.path)
        action = request.POST.get("action")
        if action in {"cancel", "restart"}:
            del request.session[key]
            return (
                HttpResponseRedirect(request.path)
                if action == "restart"
                else redirect("workspace:workspaces_countryprogram_change", program.pk)
            )
        if action not in targets or (
            step != "review" and (request.POST.get("scope", "") != step or (step and step not in draft["checksums"]))
        ):
            return HttpResponseBadRequest()

    context = {**context, "targets": targets}
    if step == "review":
        return _review_step(request, context, key, draft) if draft else HttpResponseRedirect(request.path)
    return _show_step(request, context, key, draft or new_draft(), step)


def _current_form(request: HttpRequest, draft: ProgramConfigurationDraft, step: str) -> bool:
    if step == "review":
        review = draft.get("review")
        return bool(review and request.POST.get("review_id") == review["id"])
    return request.POST.get("version") == draft["version"]


def _errors(exc: ValidationError) -> list[str]:
    if hasattr(exc, "error_dict"):
        return [f"{key}: {message}" for key, errors in exc.message_dict.items() for message in errors]
    return exc.messages


def _review_step(
    request: HttpRequest, context: dict[str, Any], key: str, draft: ProgramConfigurationDraft
) -> HttpResponse:
    program = context["original"]
    user = cast("User", request.user)
    errors = []
    if request.method == "POST":
        review = draft["review"]
        action = request.POST["action"]
        available = review.get("mappings", {})
        selected = set(request.POST.getlist("copy"))
        if not selected <= available.keys() or (action == "save" and not review["checksum"]):
            return HttpResponseBadRequest()
        if review["checksum"]:
            draft["copies"] = {k: available[k] for k in sorted(selected)}
            draft["names"] = {k: request.POST.get(f"name-{k}", "").strip() for k in review.get("names", [])}
        if action != "save":
            request.session[key] = edit_draft(draft, draft["version"])
            target = context["targets"][action]
            return HttpResponseRedirect(f"{request.path}?step={target}" if target else request.path)
        try:
            save_configuration(
                program,
                draft,
                review["id"],
                draft["names"],
                can_change=partial(can_configure_program, request),
                user=user,
            )
        except ValidationError as exc:
            errors = _errors(exc)
        else:
            del request.session[key]
            messages.success(request, _("Programme configuration saved."))
            return redirect("workspace:workspaces_countryprogram_change", program.pk)

    try:
        changes = prepare_review(program, draft)
        context.update(review_context(program, draft, changes, user))
    except ValidationError as exc:
        errors = _errors(exc)
        draft["review"] = {"id": uuid4().hex, "checksum": "", "locks": {}}
    request.session[key] = draft
    context.update(title=_("Review & Save"), draft=draft, problems=errors)
    return render(request, "workspace/program/wizard/review.html", context)


def _show_step(
    request: HttpRequest, context: dict[str, Any], key: str, draft: ProgramConfigurationDraft, step: str
) -> HttpResponse:
    program = context["original"]
    first_visit = (step or "settings") not in draft["checksums"]
    template = "fields" if step else "settings"
    action = request.POST.get("action", "")
    form: BeneficiaryForm | ProgramSettingsForm
    try:
        if step:
            context["title"] = _("People") if program.is_social_worker_program else step.title()
            form = BeneficiaryForm(
                request.POST or None,
                program=program,
                draft=draft,
                scope=BeneficiaryScope(step),
                editing=request.GET.getlist("default"),
            )
        else:
            form = ProgramSettingsForm(request.POST or None, program=program, draft=draft)
    except ValidationError as exc:
        context["error"] = exc.messages[0]
        if step and getattr(exc, "code", None) == "stale" and (exc.params or {}).get("step") == step:
            if action == "reset_step":
                request.session[key] = reset_step(draft, BeneficiaryScope(step), request.POST["version"])
                return HttpResponseRedirect(f"{request.path}?step={step}")
            context["reset_scope"] = step
    else:
        if action == "reset_step":
            return HttpResponseBadRequest()
        context["form"] = form
        if form.is_valid():
            return _advance(request, key, form, context["targets"][action])

    if first_visit:
        request.session[key] = draft
    return render(request, f"workspace/program/wizard/{template}.html", {**context, "draft": draft})
