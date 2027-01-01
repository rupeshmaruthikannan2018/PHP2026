"""django-todo, unchanged. Only base.html (menu and Bootstrap, which the app expects from its host) and the login page are ours."""
import os
BASE = os.environ["BENCH_DATA"]
SECRET_KEY = "bench"; DEBUG = False; ALLOWED_HOSTS = ["*"]; SITE_ID = 1; USE_TZ = False; TIME_ZONE = "UTC"
STATIC_URL = "/static/"; MEDIA_ROOT = BASE + "/media"; MEDIA_URL = "/media/"; ROOT_URLCONF = "todo_urls"
INSTALLED_APPS = ["django.contrib.admin", "django.contrib.auth", "django.contrib.contenttypes", "django.contrib.sessions", "django.contrib.messages", "django.contrib.staticfiles", "django.contrib.sites", "dal", "dal_select2", "todo"]
MIDDLEWARE = ["django.contrib.sessions.middleware.SessionMiddleware", "django.middleware.common.CommonMiddleware", "django.middleware.csrf.CsrfViewMiddleware", "django.contrib.auth.middleware.AuthenticationMiddleware", "django.contrib.messages.middleware.MessageMiddleware"]
TEMPLATES = [{"BACKEND": "django.template.backends.django.DjangoTemplates", "DIRS": [os.path.join(os.path.dirname(__file__), "templates/todo_host")], "APP_DIRS": True, "OPTIONS": {"context_processors": ["django.template.context_processors.request", "django.contrib.auth.context_processors.auth", "django.contrib.messages.context_processors.messages"]}}]
DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": BASE + "/db.sqlite3", "OPTIONS": {"timeout": 20}}}
EMAIL_BACKEND = "django.core.mail.backends.dummy.EmailBackend"
DEFAULT_AUTO_FIELD = "django.db.models.AutoField"
LOGIN_URL = "/login/"; LOGIN_REDIRECT_URL = "/"; LOGOUT_REDIRECT_URL = "/login/"
TODO_STAFF_ONLY = False; TODO_DEFAULT_LIST_SLUG = "office"
