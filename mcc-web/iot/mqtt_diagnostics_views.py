# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from __future__ import annotations

import time
from datetime import datetime

from django.contrib.admin.views.decorators import staff_member_required
from django.contrib.auth.decorators import user_passes_test
from django.shortcuts import render
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from iot.mqtt.diagnostics import build_global_diagnostics, build_overview_rows


def user_can_view_mqtt_diagnostics(user) -> bool:
    return user.is_active and user.is_staff and user.has_perm("iot.view_mqtt_diagnostics")


@user_passes_test(user_can_view_mqtt_diagnostics)
@staff_member_required
def mqtt_diagnostics_overview(request):
    refresh_sys = request.GET.get("refresh_sys") == "1"
    global_diag = build_global_diagnostics(refresh_sys=refresh_sys)
    rows = build_overview_rows()
    context = {
        "title": _("MQTT-Diagnose"),
        "global_diag": global_diag,
        "rows": rows,
        "refresh_interval_sec": 30,
    }
    return render(request, "admin/iot/mqtt_diagnostics.html", context)


def format_epoch_display(epoch: float | None) -> str:
    if not epoch:
        return "—"
    return timezone.localtime(
        datetime.fromtimestamp(epoch, tz=timezone.utc)
    ).strftime("%H:%M:%S")


def seconds_since(epoch: float | None) -> int | None:
    if not epoch:
        return None
    return int(time.time() - epoch)