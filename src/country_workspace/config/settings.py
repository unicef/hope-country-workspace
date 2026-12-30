from pathlib import Path

from . import env

SETTINGS_DIR = Path(__file__).parent
PACKAGE_DIR = SETTINGS_DIR.parent
DEVELOPMENT_DIR = PACKAGE_DIR.parent.parent

DEBUG = env.bool("DEBUG")

DATABASES = {
    "default": env.db("DATABASE_URL"),
}

INSTALLED_APPS = (
    "country_workspace.web",
    "country_workspace.workspaces.theme",
    "django.contrib.contenttypes",
    "django.contrib.auth",
    "django.contrib.humanize",
    "django.contrib.messages",
    "django.contrib.sessions",
    "django.contrib.sites",
    "django.contrib.sitemaps",
    "django.contrib.staticfiles",
    "django.contrib.postgres",
    "unicef_security",
    "csp",
    "country_workspace.apps.HCWAdminConfig",
    # ddt
    "debug_toolbar",
    "django_sysinfo",
    "flags",
    "pghistory",
    "pgtrigger",
    "pghistory.admin",
    "tailwind",
    "django_select2",
    "social_django",
    "admin_extra_buttons",
    "adminactions",
    "adminfilters",
    "adminfilters.depot",
    "constance",
    "rest_framework",
    "jsoneditor",
    "django_celery_beat",
    "django_celery_results",
    "django_celery_boost",
    "drf_spectacular",
    "drf_spectacular_sidecar",
    "hope_flex_fields",
    "hope_smart_import",
    "hope_smart_export",
    "smart_env",
    "smart_admin.apps.SmartTemplateConfig",
    "anymail",
    "country_workspace.security",
    "country_workspace.apps.HCWConfig",
    "country_workspace.workspaces.apps.Config",
    "country_workspace.versioning",
    "country_workspace.cache",
    "country_workspace.notifications",
    "streaming",
    "country_workspace.stream.apps.StreamConfig",
    # these should be optional in the future
    "country_workspace.contrib.hope.apps.Config",
    "country_workspace.contrib.aurora.apps.Config",
    "country_workspace.contrib.kobo.apps.Config",
    "country_workspace.contrib.ona.apps.Config",
    *env("EXTRA_APPS"),
)

MIDDLEWARE = (
    "country_workspace.middleware.state.StateClearMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "country_workspace.middleware.state.StateSetMiddleware",
    "django.middleware.common.CommonMiddleware",
    "country_workspace.middleware.history.HistoryMiddleware",
    "csp.middleware.CSPMiddleware",
    "debug_toolbar.middleware.DebugToolbarMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "country_workspace.middleware.exception.ExceptionMiddleware",
    "country_workspace.cache.middleware.UpdateCacheMiddleware",
    "country_workspace.cache.middleware.FetchFromCacheMiddleware",
    *env("EXTRA_MIDDLEWARES"),
)

AUTHENTICATION_BACKENDS = (
    "social_core.backends.azuread_tenant.AzureADTenantOAuth2",
    "unicef_security.backends.PermissionsBackend",
    "country_workspace.workspaces.backend.TenantBackend",
    *env("EXTRA_AUTHENTICATION_BACKENDS"),
)

# path
MEDIA_ROOT = env("MEDIA_ROOT")
MEDIA_URL = env("MEDIA_URL")
STATIC_ROOT = env("STATIC_ROOT")
STATIC_URL = env("STATIC_URL")
# #
STATICFILES_FINDERS = [
    "django.contrib.staticfiles.finders.AppDirectoriesFinder",
]

STORAGES = {
    "default": env.storage("FILE_STORAGE_DEFAULT"),
    "staticfiles": env.storage("FILE_STORAGE_STATIC"),
    "media": env.storage("FILE_STORAGE_MEDIA"),
    "hope": env.storage("FILE_STORAGE_HOPE"),
}

SECRET_KEY = env("SECRET_KEY")
ALLOWED_HOSTS = env("ALLOWED_HOSTS")

LOGIN_URL = "/login/"
LOGIN_REDIRECT_URL = "/"
LOGOUT_URL = "/accounts/logout"
LOGOUT_REDIRECT_URL = "/"

TIME_ZONE = env("TIME_ZONE")

# Language code for this installation. All choices can be found here:
# http://www.i18nguy.com/unicode/language-identifiers.html
LANGUAGE_CODE = "en-us"
ugettext = lambda s: s
LANGUAGES = (
    ("es", ugettext("Spanish")),  # type: ignore[no-untyped-call]
    ("fr", ugettext("French")),  # type: ignore[no-untyped-call]
    ("en", ugettext("English")),  # type: ignore[no-untyped-call]
    ("ar", ugettext("Arabic")),  # type: ignore[no-untyped-call]
)

DEFAULT_AUTO_FIELD = "django.db.models.AutoField"
SITE_ID = 1
INTERNAL_IPS = ["127.0.0.1", "localhost"]

USE_I18N = True
USE_TZ = True

CACHE_URL = env("CACHE_URL")
SELECT2_CACHE = env("SELECT2_CACHE")
CACHES = {
    "default": {
        "BACKEND": "redis_lock.django_cache.RedisCache",
        "LOCATION": CACHE_URL,
        "OPTIONS": {
            "CLIENT_CLASS": "django_redis.client.DefaultClient",
            "SOCKET_TIMEOUT": 70,
        },
    },
    "sessions": {
        "BACKEND": "django_redis.cache.RedisCache",
        "LOCATION": env("SESSION_CACHE_LOCATION"),
        "OPTIONS": {
            "CLIENT_CLASS": "django_redis.client.DefaultClient",
            "IGNORE_EXCEPTIONS": True,
        },
    },
    "select2": {
        "BACKEND": "django_redis.cache.RedisCache",
        "LOCATION": SELECT2_CACHE or CACHE_URL,
        "OPTIONS": {
            "CLIENT_CLASS": "django_redis.client.DefaultClient",
            "SOCKET_TIMEOUT": 70,
        },
    },
}
DJANGO_REDIS_LOG_IGNORED_EXCEPTIONS = True

# Bitcaster Configuration
BITCASTER_API_URL = env("BITCASTER_API_URL")
BITCASTER_ENABLED = env("BITCASTER_ENABLED")
BITCASTER_API_KEY = env("BITCASTER_API_KEY")
BITCASTER_ORGANIZATION_SLUG = env("BITCASTER_ORGANIZATION_SLUG")
BITCASTER_PROJECT_SLUG = env("BITCASTER_PROJECT_SLUG")
BITCASTER_APPLICATION_SLUG = env("BITCASTER_APPLICATION_SLUG")

SELECT2_CACHE_BACKEND = "select2"

X_FRAME_OPTIONS = "SAMEORIGIN"

SECURE_PROXY_SSL_HEADER = env("SECURE_PROXY_SSL_HEADER")
SECURE_SSL_REDIRECT = env("SECURE_SSL_REDIRECT")
SECURE_HSTS_SECONDS = env("SECURE_HSTS_SECONDS")
SECURE_HSTS_INCLUDE_SUBDOMAINS = env("SECURE_HSTS_INCLUDE_SUBDOMAINS")
SECURE_HSTS_PRELOAD = env("SECURE_HSTS_PRELOAD")
SECURE_CONTENT_TYPE_NOSNIFF = env("SECURE_CONTENT_TYPE_NOSNIFF")
SECURE_REFERRER_POLICY = env("SECURE_REFERRER_POLICY")
# The obsolete X-XSS-Protection header is deliberately NOT set, see
# https://owasp.org/www-project-secure-headers/#x-xss-protection

ROOT_URLCONF = "country_workspace.config.urls"
WSGI_APPLICATION = "country_workspace.config.wsgi.application"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [str(PACKAGE_DIR / "templates")],
        "APP_DIRS": False,
        "OPTIONS": {
            "loaders": [
                "django.template.loaders.app_directories.Loader",
                "django.template.loaders.filesystem.Loader",
            ],
            "context_processors": [
                "constance.context_processors.config",
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "social_django.context_processors.backends",
                "social_django.context_processors.login_redirect",
                "unicef_security.context_processors.current_state",
            ],
            "libraries": {
                "staticfiles": "django.templatetags.static",
                "i18n": "django.templatetags.i18n",
            },
        },
    },
]

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {
        "console": {
            "level": "DEBUG",
            "class": "logging.StreamHandler",
        },
    },
    "loggers": {
        "": {
            "handlers": ["console"],
            "level": env("LOGGING_LEVEL"),
        },
        "celery": {
            "level": "ERROR",
        },
    },
}
SILENCED_SYSTEM_CHECKS = ["admin.E108", "models.E034"]

CSRF_COOKIE_SECURE = env("CSRF_COOKIE_SECURE")
SESSION_ENGINE = "django.contrib.sessions.backends.cached_db"
SESSION_CACHE_ALIAS = "sessions"
SESSION_COOKIE_AGE = env("SESSION_COOKIE_AGE")
SESSION_COOKIE_SECURE = env("SESSION_COOKIE_SECURE")
SESSION_EXPIRE_AT_BROWSER_CLOSE = env("SESSION_EXPIRE_AT_BROWSER_CLOSE")
CSRF_TRUSTED_ORIGINS = env("CSRF_TRUSTED_ORIGINS")

AUTH_USER_MODEL = "country_workspace.User"
SUPERUSERS = env("SUPERUSERS")

ADMIN_PANEL_URL = env("ADMIN_PANEL_URL")

from .fragments.app import *  # noqa: E402, F403
from .fragments.celery import *  # noqa: E402, F403
from .fragments.constance import *  # noqa: E402, F403
from .fragments.csp import *  # noqa: E402, F403
from .fragments.debug_toolbar import *  # noqa: E402, F403
from .fragments.flags import *  # noqa: E402, F403
from .fragments.flex_fields import *  # noqa: E402, F403
from .fragments.jsoneditor import *  # noqa: E402, F403
from .fragments.kobo import *  # noqa: E402, F403
from .fragments.rest_framework import *  # noqa: E402, F403
from .fragments.root import *  # noqa: E402, F403
from .fragments.sentry import *  # noqa: E402, F403
from .fragments.social_auth import *  # noqa: E402, F403
from .fragments.spectacular import *  # noqa: E402, F403
from .fragments.tailwind import *  # noqa: E402, F403
from .fragments.mail import *  # noqa: E402, F403
from .fragments.dedup import *  # noqa: E402, F403
from .fragments.streaming import *  # noqa: E402, F403
