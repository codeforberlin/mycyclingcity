# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# @file    server_control.py
# @author  Roland Rutz
# @note    This code was developed with the assistance of AI (LLMs).

#
"""
Admin views for server control (start, stop, restart).

Allows superusers to control the Gunicorn server from the Admin GUI.
"""

import logging

from django.conf import settings
from django.contrib.admin.views.decorators import staff_member_required
from django.contrib.auth.decorators import user_passes_test
from django.http import JsonResponse
from django.shortcuts import render
from django.utils.translation import gettext_lazy as _
from pathlib import Path

from mgmt.server_monitoring import get_health_checks, get_server_metrics
from mgmt.services.server_runtime import (
    get_compose_stack_overview,
    get_status,
    resolve_backend,
    run_action,
)

logger = logging.getLogger(__name__)


def is_superuser(user):
    """Check if user is superuser."""
    return user.is_superuser


@user_passes_test(is_superuser)
@staff_member_required
def server_control(request):
    """Main server control page."""
    script_path = Path(settings.BASE_DIR) / "scripts" / "mcc-web.sh"
    status_info = get_status()
    runtime_backend = resolve_backend()

    try:
        from mgmt.models import GunicornConfig

        gunicorn_config = GunicornConfig.get_config()
        gunicorn_log_level = gunicorn_config.get_log_level_display()
    except Exception:
        gunicorn_log_level = _("Nicht verfügbar")
        gunicorn_config = None

    metrics = get_server_metrics()
    health_checks = get_health_checks()
    compose_stack = get_compose_stack_overview()

    context = {
        "title": _("Server Control"),
        "status": status_info,
        "compose_stack": compose_stack,
        "script_path": script_path,
        "runtime_backend": runtime_backend,
        "gunicorn_log_level": gunicorn_log_level,
        "gunicorn_config": gunicorn_config,
        "metrics": metrics,
        "health_checks": health_checks,
    }

    return render(request, "admin/mgmt/server_control.html", context)


@user_passes_test(is_superuser)
@staff_member_required
def server_action(request, action):
    """Perform server action (start, stop, restart, reload, status)."""
    logger.info(
        "Server action requested: action=%s user=%s method=%s",
        action,
        request.user,
        request.method,
    )
    if request.method != "POST":
        return JsonResponse({"error": "Only POST requests allowed"}, status=405)

    try:
        payload = run_action(action, username=str(request.user))
    except Exception as exc:
        logger.exception("Server action error: action=%s", action)
        return JsonResponse({"success": False, "error": str(exc)}, status=500)

    http_status = payload.pop("http_status", 200 if payload.get("success") else 500)
    return JsonResponse(payload, status=http_status)


@user_passes_test(is_superuser)
@staff_member_required
def server_metrics_api(request):
    """API endpoint for AJAX requests to get server metrics."""
    metrics = get_server_metrics()
    return JsonResponse(metrics, json_dumps_params={"default": str})


@user_passes_test(is_superuser)
@staff_member_required
def server_health_api(request):
    """API endpoint for AJAX requests to get health checks."""
    health_checks = get_health_checks()
    return JsonResponse(health_checks, json_dumps_params={"default": str})