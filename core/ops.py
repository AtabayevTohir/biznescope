"""One-time setup endpoint for serverless deployments (no shell on Vercel).

Enabled only while the SETUP_TOKEN environment variable is set. POST the token to run
`migrate` or `seed_demo`. Remove SETUP_TOKEN from the project afterwards to disable it.
"""
import hmac
import io
import logging
import os

from django.core.management import call_command
from django.http import Http404, HttpResponse
from django.shortcuts import render
from django.views.decorators.cache import never_cache

from core.security import client_ip, is_locked
from core.models import LoginAttempt

log = logging.getLogger("core")
ACTIONS = {"migrate": ("migrate", ["--noinput"]), "seed": ("seed_demo", [])}


@never_cache
def setup(request):
    token = os.environ.get("SETUP_TOKEN", "")
    if len(token) < 32:  # disabled unless a long token is configured
        raise Http404()
    result = None
    if request.method == "POST":
        ip = client_ip(request)
        if is_locked("__setup__", ip):
            return HttpResponse("Too many attempts", status=429, content_type="text/plain")
        given = request.POST.get("token", "")
        if not hmac.compare_digest(given.encode(), token.encode()):
            LoginAttempt.objects.create(username="__setup__", ip=ip)
            log.warning("Bad setup token from %s", ip)
            return HttpResponse("Forbidden", status=403, content_type="text/plain")
        action = request.POST.get("action")
        if action not in ACTIONS:
            return HttpResponse("Unknown action", status=400, content_type="text/plain")
        cmd, args = ACTIONS[action]
        out = io.StringIO()
        try:
            call_command(cmd, *args, stdout=out, stderr=out)
            result = f"OK: {cmd}\n\n{out.getvalue()}"
        except Exception as e:  # report to the operator only
            log.exception("Setup action %s failed", action)
            result = f"FAILED: {cmd}: {type(e).__name__}: {e}\n\n{out.getvalue()}"
    return render(request, "core/ops_setup.html", {"result": result})


STEPS = {
    "migrate": ("migrate", ["--noinput"]),
    "style": ("seed_demo", ["--part", "style"]),
    "market": ("seed_demo", ["--part", "market"]),
    "extras": ("seed_demo", ["--part", "extras"]),
}


@never_cache
def bootstrap(request, step):
    """First-deploy bootstrap without a typed secret.

    Works only while ALLOW_BOOTSTRAP=1 is set AND no real (non-demo) users exist, so it can never touch
    a database that real shops already use. Remove ALLOW_BOOTSTRAP after setup; the URL then returns 404.
    """
    if os.environ.get("ALLOW_BOOTSTRAP") != "1" or step not in STEPS:
        raise Http404()
    if step != "migrate":
        from django.conf import settings
        from django.contrib.auth.models import User
        try:
            if User.objects.exclude(username__in=settings.DEMO_USERNAMES).exists():
                raise Http404()
        except Exception as e:
            if isinstance(e, Http404):
                raise
            return HttpResponse("Run migrate first", status=409, content_type="text/plain")
    cmd, args = STEPS[step]
    out = io.StringIO()
    try:
        call_command(cmd, *args, stdout=out, stderr=out)
    except Exception as e:
        log.exception("Bootstrap step %s failed", step)
        return HttpResponse(f"FAILED {step}: {type(e).__name__}", status=500, content_type="text/plain")
    return HttpResponse(f"OK {step}\n" + out.getvalue()[-1500:], content_type="text/plain")
