from django.contrib import admin
from django.contrib.auth.views import LoginView
from django.shortcuts import render
from django.urls import include, path
from django.views.i18n import JavaScriptCatalog


def home(request):
    from appointment.models import Service
    return render(request, "clinic_home.html", {"services": Service.objects.all()})


urlpatterns = [path("", home), path("login/", LoginView.as_view()), path("admin/", admin.site.urls), path("jsi18n/", JavaScriptCatalog.as_view(), name="javascript-catalog"), path("appointment/", include("appointment.urls"))]
