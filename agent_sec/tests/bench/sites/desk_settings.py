"""django-helpdesk, unchanged, with its own templates."""
import os
BASE = os.environ["BENCH_DATA"]
SECRET_KEY = "bench"; DEBUG = False; ALLOWED_HOSTS = ["*"]; SITE_ID = 1; USE_TZ = True; TIME_ZONE = "UTC"
STATIC_URL = "/static/"; MEDIA_ROOT = BASE + "/media"; MEDIA_URL = "/media/"; ROOT_URLCONF = "desk_urls"
INSTALLED_APPS = ["django.contrib.admin", "django.contrib.auth", "django.contrib.contenttypes", "django.contrib.sessions", "django.contrib.messages", "django.contrib.staticfiles", "django.contrib.sites", "django.contrib.humanize", "bootstrap4form", "rest_framework", "helpdesk"]
MIDDLEWARE = ["django.contrib.sessions.middleware.SessionMiddleware", "django.middleware.common.CommonMiddleware", "django.middleware.csrf.CsrfViewMiddleware", "django.contrib.auth.middleware.AuthenticationMiddleware", "django.contrib.messages.middleware.MessageMiddleware"]
TEMPLATES = [{"BACKEND": "django.template.backends.django.DjangoTemplates", "APP_DIRS": True, "OPTIONS": {"context_processors": ["django.template.context_processors.debug", "django.template.context_processors.request", "django.contrib.auth.context_processors.auth", "django.contrib.messages.context_processors.messages"]}}]
DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": BASE + "/db.sqlite3"}}
EMAIL_BACKEND = "django.core.mail.backends.dummy.EmailBackend"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
LOGIN_URL = "helpdesk:login"; LOGIN_REDIRECT_URL = "helpdesk:home"
HELPDESK_PUBLIC_ENABLED = True; HELPDESK_KB_ENABLED = True; HELPDESK_TEAMS_MODE_ENABLED = False; HELPDESK_ACTIVATE_API_ENDPOINT = False
