# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from __future__ import annotations

import time
from datetime import datetime

from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.contrib.auth.decorators import user_passes_test
from django.shortcuts import redirect, render
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.http import require_http_methods

from iot.mqtt.diagnostics import build_global_diagnostics, build_overview_rows


def user_can_view_mqtt_diagnostics(user) -> bool:
    return user.is_active and user.is_staff and user.has_perm("iot.view_mqtt_diagnostics")


def user_can_sync_mqtt_broker_acl(user) -> bool:
    return user.is_active and user.is_staff and user.has_perm("iot.sync_mqtt_broker_acl")


@user_passes_test(user_can_view_mqtt_diagnostics)
@staff_member_required
@require_http_methods(["GET", "POST"])
def mqtt_diagnostics_overview(request):
    if request.method == "POST" and request.POST.get("action") == "sync_acl":
        if not user_can_sync_mqtt_broker_acl(request.user):
            messages.error(request, _("Keine Berechtigung zum Synchronisieren der MQTT-Broker-ACL."))
            return redirect("admin:iot_mqtt_diagnostics")
        from iot.mqtt.acl_sync import sync_broker_acl

        try:
            result = sync_broker_acl(reload_broker=True)
            msg = _(
                "MQTT-Broker-ACL synchronisiert (%(count)s Benutzer)."
            ) % {"count": result.get("user_count", 0)}
            reload_info = result.get("reload") or {}
            if reload_info.get("ok"):
                msg += " " + _("Mosquitto neu geladen (SIGHUP).")
            elif not reload_info.get("skipped"):
                msg += " " + _(
                    "Dateien geschrieben; Mosquitto-Reload fehlgeschlagen — Container ggf. neu starten."
                )
            else:
                msg += " " + _(
                    "Dateien geschrieben; Broker-Reload übersprungen (kein Docker-Socket)."
                )
            messages.success(request, msg)
            if result.get("ephemeral_ingest_password"):
                messages.warning(
                    request,
                    _("MQTT_INGEST_PASSWORD nicht gesetzt; ephemeres Ingest-Passwort erzeugt."),
                )
        except PermissionError as exc:
            messages.error(request, str(exc))
        except Exception as exc:
            messages.error(
                request,
                _("MQTT-Broker-ACL-Sync fehlgeschlagen: %(err)s") % {"err": exc},
            )
        return redirect("admin:iot_mqtt_diagnostics")

    refresh_sys = request.GET.get("refresh_sys") == "1"
    global_diag = build_global_diagnostics(refresh_sys=refresh_sys)
    rows = build_overview_rows()
    context = {
        "title": _("MQTT-Diagnose"),
        "global_diag": global_diag,
        "rows": rows,
        "refresh_interval_sec": 30,
        "can_sync_acl": user_can_sync_mqtt_broker_acl(request.user),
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
