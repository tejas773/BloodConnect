"""
URL configuration for bloodconnect project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/6.1/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""
import logging

from django.contrib import admin
from django.db import connection
from django.http import HttpResponse
from django.urls import include, path

logger = logging.getLogger(__name__)


def health_check(request):
    """Lightweight health check endpoint for Render (verifies app & PostgreSQL connectivity)."""
    try:
        with connection.cursor() as cursor:
            cursor.execute('SELECT 1')
        return HttpResponse('OK', content_type='text/plain', status=200)
    except Exception:
        logger.exception('Health check database connectivity error')
        return HttpResponse('Service unavailable', content_type='text/plain', status=503)


urlpatterns = [
    path('healthz', health_check, name='health_check'),
    path('admin/', admin.site.urls),
    path('', include('donors.urls')),
]
