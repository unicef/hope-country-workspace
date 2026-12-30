from functools import partial
from typing import TYPE_CHECKING, Any, cast
from urllib.parse import quote, urlencode
from uuid import uuid4

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.http import HttpRequest, HttpResponse, HttpResponseBadRequest, HttpResponseRedirect
from django.shortcuts import redirect, render
from django.utils.translation import gettext as _

from country_workspace.models.program import BeneficiaryScope

from ..policy import can_configure_program, can_view_blocking_job
from .constants import HELP_TEXTS
from .draft import ProgramConfigurationDraft, edit_draft, new_draft
from .forms import BeneficiaryForm, ProgramSettingsForm
from .labels import beneficiary_label
from .review import review_context
from .save import prepare_review, save_configuration

if TYPE_CHECKING:
    from country_workspace.models import User


def _targets(request: HttpRequest, steps: tuple[str, ...], index: int) -> dict[str, str]:
    step = steps[index]
    if step == "review":
        return {"settings": "", "save": "", **{name: name for name in steps[1:]}}
    targets = {"review": "review"}
    if index:
        targets["back"] = steps[index - 1]
    if steps[index + 1] != "review":
        targets["next"] = steps[index + 1]
    if step and request.method == "POST":
        targets["add_alien_field"] = step
        if request.GET.get("default"):
            targets.update(apply_defaults=step, cancel_defaults=step)
        else:
            targets["add_field"] = step
            action = request.POST.get("action", "")
            if action.startswith(("remove_field:", "edit_default:", "clear_default:")) or (
                step == "individual" and action.startswith(("documents:", "accounts:"))
            ):
                targets[action] = step
    return targets


def _advance(request: HttpRequest, key: str, form: BeneficiaryForm | ProgramSettingsForm, target: str) -> HttpResponse:
    request.session[key] = form.draft
    if isinstance(form, BeneficiaryForm):
        title = beneficiary_label(form.program, form.scope)
        for warning in form.alien_warnings(changes_only=True):
            messages.warning(request, f"{title} · {warning}")
        if form.action in {"apply_defaults", "cancel_defaults"} or form.action.startswith(
            ("edit_default:", "clear_default:")
        ):
            name = form.editor.name if form.editor else form.action.partition(":")[2]
            param = "default" if form.action.startswith("edit_default:") else "focus"
            query = urlencode({"step": target, param: name})
            return HttpResponseRedirect(f"{request.path}?{query}#default-{quote(name)}")
        if form.action == "add_alien_field":
            return HttpResponseRedirect(f"{request.path}?step={target}&group=alien-fields#alien-fields")
        if form.add_field and form.add_field.is_bound:
            query = urlencode({"step": target, "group": "fields", "added": form.add_field.cleaned_data["name"]})
            return HttpResponseRedirect(f"{request.path}?{query}#fields")
        if form.group or form.removing:
            group = form.group.prefix if form.group else "fields"
            return HttpResponseRedirect(f"{request.path}?step={target}&group={group}#{group}")
    return HttpResponseRedirect(f"{request.path}?step={target}" if target else request.path)


def wizard_step(request: HttpRequest, context: dict[str, Any]) -> HttpResponse:
    program = context["original"]
    key = f"programme_setup:{program.pk}"
    draft: ProgramConfigurationDraft | None = request.session.get(key)
    step = request.GET.get("step", "")
    steps = (
        ("", "individual", "review") if program.is_social_worker_program else ("", "household", "individual", "review")
    )
    if step not in steps:
        stale = step == "household" and draft and step in draft["checksums"]
        return HttpResponseRedirect(request.path) if stale else HttpResponseBadRequest()

    index = steps.index(step)
    targets = _targets(request, steps, index)
    if request.method == "POST":
        if not draft or not _current_form(request, draft, step):
            messages.warning(request, _("This form is out of date. Reopen the wizard."))
            return HttpResponseRedirect(request.path)
        action = request.POST.get("action")
        if action == "cancel":
            del request.session[key]
            return redirect("workspace:workspaces_countryprogram_change", program.pk)
        if action not in targets or (
            step != "review" and (request.POST.get("scope", "") != step or (step and step not in draft["checksums"]))
        ):
            return HttpResponseBadRequest()

    context = {
        **context,
        "targets": targets,
        "step_number": index + 1,
        "step_count": len(steps),
        "help_texts": HELP_TEXTS,
    }
    if step == "review":
        context["edit_steps"] = {
            scope or "settings": beneficiary_label(program, scope) if scope else _("Programme Settings")
            for scope in steps[:-1]
        }
        return _review_step(request, context, key, draft) if draft else HttpResponseRedirect(request.path)
    return _show_step(request, context, key, draft or new_draft(), step)


def _current_form(request: HttpRequest, draft: ProgramConfigurationDraft, step: str) -> bool:
    if step == "review":
        review = draft.get("review")
        return bool(review and request.POST.get("review_id") == review["id"])
    return request.POST.get("version") == draft["version"]


def _review_error(context: dict[str, Any], exc: ValidationError) -> None:
    if getattr(exc, "code", None) == "stale":
        context["error"] = exc
    elif hasattr(exc, "error_dict"):
        context["problems"] = [f"{key}: {message}" for key, errors in exc.message_dict.items() for message in errors]
    else:
        context["problems"] = exc.messages


def _submit_review(
    request: HttpRequest, context: dict[str, Any], key: str, draft: ProgramConfigurationDraft
) -> HttpResponse:
    program = context["original"]
    user = cast("User", request.user)
    review = draft["review"]
    action = request.POST["action"]
    available = review.get("mappings", {})
    selected = set(request.POST.getlist("copy"))
    if not selected <= available.keys() or (action == "save" and not review["checksum"]):
        return HttpResponseBadRequest()
    if available:
        draft["copies"] = {k: available[k] for k in sorted(selected)}
    if action != "save":
        request.session[key] = edit_draft(draft, draft["version"])
        target = context["targets"][action]
        return HttpResponseRedirect(f"{request.path}?step={target}" if target else request.path)
    save_configuration(
        program,
        draft,
        review["id"],
        can_change=partial(can_configure_program, request),
        user=user,
    )
    del request.session[key]
    messages.success(request, _("Programme configuration saved."))
    return redirect("workspace:workspaces_countryprogram_change", program.pk)


def _review_step(
    request: HttpRequest, context: dict[str, Any], key: str, draft: ProgramConfigurationDraft
) -> HttpResponse:
    program = context["original"]
    user = cast("User", request.user)
    if request.method == "POST":
        try:
            return _submit_review(request, context, key, draft)
        except ValidationError as exc:
            _review_error(context, exc)

    if "error" not in context:
        try:
            changes = prepare_review(program, draft)
            context.update(review_context(program, draft, changes, user))
            if blocker := changes.blocker:
                context["blocked_reason"] = blocker.reason
                if blocker.blocking_job_id and can_view_blocking_job(user, program):
                    context["blocking_job_id"] = blocker.blocking_job_id
                context["problems"] = [m for m in context.get("problems", []) if m != blocker.reason]
        except ValidationError as exc:
            _review_error(context, exc)
            draft.pop("review", None)
    if "error" in context or "review" not in draft:
        draft["review"] = {"id": uuid4().hex, "checksum": "", "locks": {}}
    request.session[key] = draft
    context.update(title=_("Review & Save"), draft=draft)
    return render(request, "workspace/program/wizard/review.html", context)


def _show_step(
    request: HttpRequest, context: dict[str, Any], key: str, draft: ProgramConfigurationDraft, step: str
) -> HttpResponse:
    program = context["original"]
    first_visit = (step or "settings") not in draft["checksums"]
    template = "fields" if step else "settings"
    action = request.POST.get("action", "")
    context["title"] = beneficiary_label(program, step) if step else _("Programme Settings")
    editing = request.GET.get("default") if step else None
    form: BeneficiaryForm | ProgramSettingsForm
    try:
        if step:
            context["help_texts"] = HELP_TEXTS | {"columns": HELP_TEXTS["columns"] % {"label": context["title"]}}
            form = BeneficiaryForm(
                request.POST or None,
                program=program,
                draft=draft,
                scope=BeneficiaryScope(step),
                editing=editing,
                focus=request.GET.get("focus"),
            )
        else:
            form = ProgramSettingsForm(request.POST or None, program=program, draft=draft)
    except ValidationError as exc:
        context.update(error=exc, failed_default=editing)
    else:
        context["form"] = form
        if form.is_valid():
            return _advance(request, key, form, context["targets"][action])

    if first_visit:
        request.session[key] = draft
    return render(request, f"workspace/program/wizard/{template}.html", {**context, "draft": draft})
