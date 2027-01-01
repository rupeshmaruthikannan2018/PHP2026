"""django-appointment, unchanged. Only the front page (a list of services linking to the app's own pages) is ours."""
import os
BASE = os.environ["BENCH_DATA"]
SECRET_KEY = "bench"; DEBUG = False; ALLOWED_HOSTS = ["*"]; SITE_ID = 1; USE_TZ = True; TIME_ZONE = "UTC"
STATIC_URL = "/static/"; MEDIA_ROOT = BASE + "/media"; MEDIA_URL = "/media/"; ROOT_URLCONF = "clinic_urls"
INSTALLED_APPS = ["django.contrib.admin", "django.contrib.auth", "django.contrib.contenttypes", "django.contrib.sessions", "django.contrib.messages", "django.contrib.staticfiles", "phonenumber_field", "appointment"]
MIDDLEWARE = ["django.contrib.sessions.middleware.SessionMiddleware", "django.middleware.locale.LocaleMiddleware", "django.middleware.common.CommonMiddleware", "django.middleware.csrf.CsrfViewMiddleware", "django.contrib.auth.middleware.AuthenticationMiddleware", "django.contrib.messages.middleware.MessageMiddleware"]
TEMPLATES = [{"BACKEND": "django.template.backends.django.DjangoTemplates", "DIRS": [os.path.join(os.path.dirname(__file__), "templates")], "APP_DIRS": True, "OPTIONS": {"context_processors": ["django.template.context_processors.debug", "django.template.context_processors.request", "django.contrib.auth.context_processors.auth", "django.contrib.messages.context_processors.messages"]}}]
DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": BASE + "/db.sqlite3"}}
EMAIL_BACKEND = "django.core.mail.backends.dummy.EmailBackend"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
LOGIN_URL = "/login/"; LOGIN_REDIRECT_URL = "/"
APPOINTMENT_WEBSITE_NAME = "Lakeside Clinic"; APPOINTMENT_BUFFER_TIME = 0; APPOINTMENT_LEAD_TIME = (9, 0); APPOINTMENT_FINISH_TIME = (17, 0); APPOINTMENT_SLOT_DURATION = 30
MIGRATION_MODULES = {"appointment": None}  # the package ships no migrations
