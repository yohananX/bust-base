"""
URL configuration for school project.
"""
from django.contrib import admin
from django.urls import path, include, re_path
from django.views.generic.base import RedirectView

from core.media_views import serve_media
from core.views import health

urlpatterns = [
    path('health/', health, name='health'),
    path('admin/', RedirectView.as_view(url='/secure-control-panel/', permanent=False), name='admin_redirect'),
    path('secure-control-panel/', admin.site.urls),
    path('accounts/', include('accounts.urls')),
    path('teacher/', include('academics.urls')),
    path('teacher/lessons/', include('lessons.teacher_urls')),
    path('parent/', include('students.urls')),
    path('student/', include('students.student_urls')),
    path('fees/', include('fees.urls')),
    path('payroll/', include('payroll.urls')),
    path('notifications/', include('notifications.urls')),
    path('school-admin/lessons/', include('lessons.urls')),
    path('school-admin/import/', include('data_import.urls')),
    path('school-admin/', include('school_admin.urls')),
    path('school-admin/', include('finance.urls')),
    path('', RedirectView.as_view(url='/accounts/redirect/', permanent=False), name='home'),
]

# Serve uploaded media through the authenticated, tenant-scoped view in every
# environment (development and production) instead of django.views.static.serve.
urlpatterns += [re_path(r'^media/(?P<path>.*)$', serve_media, name='media')]
