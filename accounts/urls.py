from django.urls import path
from django.contrib.auth import views as auth_views
from django.views.generic.base import RedirectView
from accounts.views import (
    ForcedPasswordChangeView,
    PostLoginRedirectView,
    ThrottledLoginView,
)

urlpatterns = [
    path('', RedirectView.as_view(url='/accounts/login/'), name='accounts_root'),
    path('login/', ThrottledLoginView.as_view(template_name='accounts/login.html'), name='login'),
    path('logout/', auth_views.LogoutView.as_view(next_page='login'), name='logout'),
    path('redirect/', PostLoginRedirectView.as_view(), name='post_login_redirect'),
    path(
        'forced-password-change/',
        ForcedPasswordChangeView.as_view(),
        name='forced_password_change',
    ),
]
