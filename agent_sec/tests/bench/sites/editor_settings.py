"""Wagtail, the editor of a website, unchanged. `club` has the one page model that every Wagtail site must bring."""
import os
BASE = os.environ["BENCH_DATA"]
SECRET_KEY = "bench"; DEBUG = False; ALLOWED_HOSTS = ["*"]; USE_TZ = True; TIME_ZONE = "UTC"; LANGUAGE_CODE = "en"
STATIC_URL = "/static/"; MEDIA_ROOT = BASE + "/media"; MEDIA_URL = "/media/"; ROOT_URLCONF = "editor_urls"
INSTALLED_APPS = ["club", *(f"wagtail.{n}" for n in ("contrib.forms", "contrib.redirects", "embeds", "sites", "users", "snippets", "documents", "images", "search", "admin")), "wagtail", "modelcluster", "taggit", "django_filters",
                  *(f"django.contrib.{n}" for n in ("auth", "contenttypes", "sessions", "messages", "staticfiles"))]
MIDDLEWARE = ["django.contrib.sessions.middleware.SessionMiddleware", "django.middleware.common.CommonMiddleware", "django.middleware.csrf.CsrfViewMiddleware", "django.contrib.auth.middleware.AuthenticationMiddleware",
              "django.contrib.messages.middleware.MessageMiddleware", "django.middleware.clickjacking.XFrameOptionsMiddleware", "wagtail.contrib.redirects.middleware.RedirectMiddleware"]
TEMPLATES = [{"BACKEND": "django.template.backends.django.DjangoTemplates", "DIRS": [], "APP_DIRS": True, "OPTIONS": {"context_processors": [
    "django.template.context_processors.request", "django.contrib.auth.context_processors.auth", "django.contrib.messages.context_processors.messages"]}}]
DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": BASE + "/db.sqlite3", "OPTIONS": {"timeout": 20}}}
EMAIL_BACKEND = "django.core.mail.backends.dummy.EmailBackend"; DEFAULT_AUTO_FIELD = "django.db.models.AutoField"
WAGTAIL_SITE_NAME = "Hill Street Club"; WAGTAILADMIN_BASE_URL = "http://127.0.0.1"; WAGTAIL_ENABLE_UPDATE_CHECK = False; WAGTAIL_ENABLE_WHATS_NEW_BANNER = False
