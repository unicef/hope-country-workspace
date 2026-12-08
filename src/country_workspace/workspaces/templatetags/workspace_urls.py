import logging
import urllib.parse
from typing import Any
from urllib.parse import urlparse, urlunparse
from django import template
from django.apps import apps
from django.contrib.admin import ModelAdmin
from django.contrib.admin.templatetags.admin_urls import (
    Resolver404,
    get_script_prefix,
    parse_qsl,
    resolve,
    unquote,
    urlencode,
)
from django.db.models import Model
from django.db.models.options import Options
from django.urls import NoReverseMatch, reverse
from django.utils.html import format_html
from django.utils.safestring import SafeString

from country_workspace.models import Program
from country_workspace.state import state
from country_workspace.workspaces.permissions import can_view_admin_link
from country_workspace.workspaces.templatetags.workspace_app import icon

logger = logging.getLogger(__name__)
register = template.Library()


ADMIN_CHANGE_VIEW = "admin:{app}_{model}_change"
ADMIN_CHANGELIST_VIEW = "admin:{app}_{model}_changelist"


def admin_link_html(url: str, query: str) -> SafeString:
    """HOPE's AdminButton: an ArrowCircleRight icon linking to the admin page."""
    return format_html(
        '<a class="admin-change-link" target="_admin" href="{}?{}" title="Admin">{}</a>', url, query, icon("admin-link")
    )


def _program_of(candidate: Any) -> Program | None:
    if isinstance(candidate, Program):
        return candidate
    program = getattr(candidate, "program", None)
    return program if isinstance(program, Program) else None


def _displayed_program(context: dict[str, Any], obj: Any) -> Program | None:
    """Return the programme the admin link belongs to, not the one in the session.

    `state.program` comes from a cookie shared by every browser tab, so it can differ from the programme on screen
    after switching programmes in another tab. The linked `obj` wins, so the permission is checked against the
    programme the link points to (e.g. the active programme in the user menu). Objects without a programme, like
    flex fields, fall back to the object being displayed.
    """
    for candidate in (obj, context.get("selected_program"), context.get("original")):
        if (program := _program_of(candidate)) is not None:
            return program
    return None


def _admin_link(
    context: dict[str, Any], obj: Model | ModelAdmin | str | None, extra: dict[str, Any]
) -> tuple[str, str] | None:
    """Return the admin URL and query for `obj`.

    None when the user isn't staff, lacks the `view_admin_link` permission, or there is no admin page.
    """
    if not (obj and state.request.user.is_staff):
        return None
    scope = _displayed_program(context, obj) or state.program or state.tenant
    if not can_view_admin_link(state.request, scope):
        return None
    try:
        if isinstance(obj, Model):
            if obj._meta.proxy_for_model:
                opts = obj._meta.proxy_for_model._meta
            else:
                opts = obj._meta
            url = reverse(ADMIN_CHANGE_VIEW.format(app=opts.app_label, model=opts.model_name), args=(obj.pk,))
        elif isinstance(obj, ModelAdmin):
            opts = obj.opts.proxy_for_model._meta
            url = reverse(ADMIN_CHANGELIST_VIEW.format(app=opts.app_label, model=opts.model_name))
        elif isinstance(obj, str):
            model = apps.get_model(obj)
            opts = model._meta
            url = reverse(ADMIN_CHANGELIST_VIEW.format(app=opts.app_label, model=opts.model_name))
        else:
            url = ""
        return url, urllib.parse.urlencode(extra) if extra else ""
    except NoReverseMatch as e:
        logger.exception(e)
    return None


@register.simple_tag(takes_context=True)
def admin_url(context: dict[str, Any], obj: Model | ModelAdmin | str | None, **extra: dict[str, Any]) -> str:
    link = _admin_link(context, obj, extra)
    if link is None:
        return ""
    return admin_link_html(*link)


@register.simple_tag(takes_context=True)
def admin_href(context: dict[str, Any], obj: Model | ModelAdmin | str | None, **extra: dict[str, Any]) -> str:
    """Return the same admin URL as `admin_url`, without the icon link, for use as a plain href."""
    link = _admin_link(context, obj, extra)
    if link is None:
        return ""
    url, query = link
    return f"{url}?{query}" if query else url


@register.filter
def workspace_urlname(value: Options, arg: str) -> str:
    return "workspace:%s_%s_%s" % (value.app_label, value.model_name, arg)


@register.filter
def admin_urlname(value: Options, arg: str) -> str:
    return "workspace:%s_%s_%s" % (value.app_label, value.model_name, arg)


@register.simple_tag(takes_context=True)
def add_preserved_filters(context: dict[str, Any], url: str, popup: bool = False, to_field: str | None = None) -> str:
    opts = context.get("opts")
    preserved_filters = context.get("preserved_filters")
    preserved_qsl = context.get("preserved_qsl")

    parsed_url = list(urlparse(url))
    parsed_qs = dict(parse_qsl(parsed_url[4]))
    merged_qs = {}

    if preserved_qsl:
        merged_qs.update(preserved_qsl)

    if opts and preserved_filters:
        preserved_filters = dict(parse_qsl(preserved_filters))

        match_url = "/%s" % unquote(url).partition(get_script_prefix())[2]
        try:
            match = resolve(match_url)
        except Resolver404:
            pass
        else:
            current_url = "%s:%s" % (match.app_name, match.url_name)
            changelist_url = "workspace:%s_%s_changelist" % (
                opts.app_label,
                opts.model_name,
            )
            if changelist_url == current_url and "_changelist_filters" in preserved_filters:
                preserved_filters = dict(parse_qsl(preserved_filters["_changelist_filters"]))

        merged_qs.update(preserved_filters)

    if popup:
        from django.contrib.admin.options import IS_POPUP_VAR

        merged_qs[IS_POPUP_VAR] = 1
    if to_field:
        from django.contrib.admin.options import TO_FIELD_VAR

        merged_qs[TO_FIELD_VAR] = to_field

    merged_qs.update(parsed_qs)

    parsed_url[4] = urlencode(merged_qs)
    return urlunparse(parsed_url)
