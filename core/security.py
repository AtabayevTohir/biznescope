"""Small security helpers: safe redirects, login throttling, CSV-injection-safe cells."""
from datetime import timedelta

from django.conf import settings
from django.contrib.auth.forms import AuthenticationForm
from django.contrib.auth.views import LoginView
from django.core.exceptions import ValidationError
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme

from core.models import LoginAttempt


def safe_next(request, candidate, fallback):
    """Return candidate only if it is a relative URL on this site, else fallback (prevents open redirects)."""
    if candidate and url_has_allowed_host_and_scheme(candidate, allowed_hosts={request.get_host()},
                                                     require_https=request.is_secure()):
        return candidate
    return fallback


def client_ip(request):
    # Vercel sets x-forwarded-for with the real client first; locally fall back to REMOTE_ADDR.
    fwd = request.META.get("HTTP_X_FORWARDED_FOR", "")
    return (fwd.split(",")[0].strip() if fwd else request.META.get("REMOTE_ADDR", ""))[:64]


def _recent(**filters):
    since = timezone.now() - timedelta(minutes=settings.LOGIN_LOCKOUT_MINUTES)
    return LoginAttempt.objects.filter(created_at__gte=since, **filters).count()


def is_locked(username, ip):
    limit = settings.LOGIN_MAX_FAILURES
    return _recent(username=username.lower()) >= limit or _recent(ip=ip) >= limit * 4


class ThrottledAuthenticationForm(AuthenticationForm):
    error_messages = {
        **AuthenticationForm.error_messages,
        "invalid_login": "Login yoki parol noto'g'ri",
        "locked": "Juda ko'p urinish. %(minutes)s daqiqadan keyin qayta urinib ko'ring",
    }

    def clean(self):
        username = (self.data.get("username") or "").strip()
        ip = client_ip(self.request) if self.request else ""
        if username and is_locked(username, ip):
            raise ValidationError(self.error_messages["locked"], code="locked",
                                  params={"minutes": settings.LOGIN_LOCKOUT_MINUTES})
        try:
            return super().clean()
        except ValidationError:
            if username:
                LoginAttempt.objects.create(username=username.lower(), ip=ip)
            raise


class ThrottledLoginView(LoginView):
    form_class = ThrottledAuthenticationForm
    template_name = "core/auth/login.html"
    redirect_authenticated_user = True

    def form_valid(self, form):
        LoginAttempt.objects.filter(username=form.get_user().username.lower()).delete()
        return super().form_valid(form)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["demo_mode"] = settings.DEMO_MODE
        return ctx


def csv_safe(value):
    """Neutralise spreadsheet formulas (=, +, -, @, tab, CR) in exported CSV cells."""
    s = "" if value is None else str(value)
    if s and s[0] in ("=", "+", "-", "@", "\t", "\r"):
        try:
            float(s)
            return s  # plain negative number
        except ValueError:
            return "'" + s
    return s
