"""Spirit, a forum, unchanged and with its own pages. Settings follow its project template."""
import os
BASE = os.environ["BENCH_DATA"]
SECRET_KEY = "bench"; DEBUG = False; ALLOWED_HOSTS = ["*"]; USE_TZ = True; USE_I18N = True; TIME_ZONE = "UTC"; LANGUAGE_CODE = "en"
STATIC_URL = "/static/"; MEDIA_ROOT = BASE + "/media"; MEDIA_URL = "/media/"; ROOT_URLCONF = "forum_urls"
INSTALLED_APPS = [f"django.contrib.{n}" for n in ("admin", "auth", "contenttypes", "sessions", "messages", "staticfiles", "humanize")] + [f"spirit.{n}" for n in (
    "core", "admin", "search", "user", "user.admin", "user.auth", "category", "category.admin", "topic", "topic.admin", "topic.favorite", "topic.moderate", "topic.notification", "topic.private", "topic.unread",
    "comment", "comment.bookmark", "comment.flag", "comment.flag.admin", "comment.history", "comment.like", "comment.poll")] + ["djconfig", "haystack"]
MIDDLEWARE = ["django.contrib.sessions.middleware.SessionMiddleware", "django.middleware.locale.LocaleMiddleware", "django.middleware.common.CommonMiddleware", "django.middleware.csrf.CsrfViewMiddleware",
              "django.contrib.auth.middleware.AuthenticationMiddleware", "django.contrib.messages.middleware.MessageMiddleware", "django.middleware.clickjacking.XFrameOptionsMiddleware",
              *(f"spirit.user.middleware.{n}Middleware" for n in ("Timezone", "LastIP", "LastSeen", "ActiveUser")), "spirit.core.middleware.PrivateForumMiddleware", "djconfig.middleware.DjConfigMiddleware"]
TEMPLATES = [{"BACKEND": "django.template.backends.django.DjangoTemplates", "DIRS": [], "APP_DIRS": True, "OPTIONS": {"context_processors": [
    "django.contrib.auth.context_processors.auth", *(f"django.template.context_processors.{n}" for n in ("debug", "i18n", "media", "static", "tz", "request")), "django.contrib.messages.context_processors.messages", "djconfig.context_processors.config"]}}]
CACHES = {n: {"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": n} for n in ("default", "st_rate_limit")}
AUTHENTICATION_BACKENDS = ["spirit.user.auth.backends.UsernameAuthBackend", "spirit.user.auth.backends.EmailAuthBackend"]
HAYSTACK_CONNECTIONS = {"default": {"ENGINE": "haystack.backends.whoosh_backend.WhooshEngine", "PATH": BASE + "/search"}}
HAYSTACK_SIGNAL_PROCESSOR = "spirit.search.signals.RealtimeSignalProcessor"
DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": BASE + "/db.sqlite3", "OPTIONS": {"timeout": 20}}}
STORAGES = {"default": {"BACKEND": "spirit.core.storage.OverwriteFileSystemStorage"}, "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}}
EMAIL_BACKEND = "django.core.mail.backends.dummy.EmailBackend"; DEFAULT_AUTO_FIELD = "django.db.models.AutoField"
LOGIN_URL = "spirit:user:auth:login"; LOGIN_REDIRECT_URL = "spirit:user:update"; LOGOUT_REDIRECT_URL = "spirit:index"; ST_SITE_URL = "http://127.0.0.1/"
