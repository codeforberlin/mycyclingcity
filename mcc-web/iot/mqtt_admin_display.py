# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from __future__ import annotations

import time
from datetime import datetime, timezone as dt_timezone

from django.urls import reverse
from django.utils import timezone
from django.utils.html import format_html
from django.utils.translation import gettext_lazy as _

from iot.mqtt.diagnostics import build_device_diagnostics


def _fmt_ts(epoch: float | None) -> str:
    if not epoch:
        return "—"
    return timezone.localtime(
        datetime.fromtimestamp(epoch, tz=dt_timezone.utc)
    ).strftime("%Y-%m-%d %H:%M:%S")


def _age_sec(epoch: float | None) -> str:
    if not epoch:
        return "—"
    return str(int(time.time() - epoch))


def _status_badge(ok: bool | None, label: str) -> str:
    if ok is None:
        color = "#6c757d"
    elif ok:
        color = "#28a745"
    else:
        color = "#dc3545"
    return format_html(
        '<span style="color:{}; font-weight:600;">{}</span>',
        color,
        label,
    )


def render_mqtt_status_display(config) -> str:
    if not config or not config.pk:
        return str(_("Speichern Sie die Konfiguration, um den MQTT-Status anzuzeigen."))

    data = build_device_diagnostics(config)
    g = data["global"]
    d = data["device"]

    broker = g["broker_tcp"]
    ingest = g["ingest"]
    overview_url = reverse("admin:iot_mqtt_diagnostics")
    logs_url = reverse("admin:mgmt_log_file_viewer", kwargs={"file_key": "iot"})

    lines = [
        format_html("<p><strong>{}</strong></p>", _("Infrastruktur")),
        format_html(
            "<ul>"
            "<li>{}: {} ({}:{})</li>"
            "<li>{}: {} ({} s, Präfix {})</li>"
            "</ul>",
            _("Broker TCP"),
            _status_badge(broker.get("ok"), _("OK") if broker.get("ok") else _("Fehler")),
            broker.get("host"),
            broker.get("port"),
            _("mqtt_ingest"),
            _status_badge(ingest.get("ok"), _("aktiv") if ingest.get("ok") else _("stale/down")),
            ingest.get("age_sec", "—"),
            g.get("topic_prefix"),
        ),
    ]

    if not d.get("mqtt_key_ok"):
        lines.append(
            format_html(
                '<p style="color:#856404;">{}</p>',
                _("Gerätespezifischer API-Key fehlt — MQTT config/fetch liefert keinen Broker-Block."),
            )
        )

    dist = d.get("distance_status") or {}
    dist_err = d.get("distance_error") or {}
    motion = d.get("motion_status") or {}

    lines.append(format_html("<p><strong>{}</strong></p>", _("Gerät (aus Ingest-Telemetrie)")))
    lines.append(
        format_html(
            "<ul>"
            "<li title=\"{}\">{}: {} / seq {} / vor {} s ({})</li>"
            "<li>{}: {}</li>"
            "<li>{}: {} (Session {})</li>"
            "<li title=\"{}\">{}: {}</li>"
            "<li>{}: {}</li>"
            "</ul>",
            d.get("distance_light_title") or "",
            _("Letzte MQTT-Distanz"),
            _fmt_ts(dist.get("last_ok_at")),
            dist.get("last_seq", "—"),
            _age_sec(dist.get("last_ok_at")),
            d.get("distance_light") or "—",
            _("Letzter Distanz-Fehler"),
            dist_err.get("reason", "—") if dist_err else "—",
            _("Letzte Motion"),
            _fmt_ts(motion.get("last_ingest_at")),
            motion.get("game_session_id", "—"),
            d.get("last_heartbeat_http_title") or "",
            _("Heartbeat (HTTPS)"),
            d.get("last_heartbeat_http") or "—",
            _("ACL-Eintrag"),
            _("ja") if d.get("acl_entry") else _("nein/unbekannt"),
        )
    )

    acl = g.get("acl_files") or {}
    if acl.get("acl_mtime"):
        lines.append(
            format_html(
                "<p><small>{}: {}</small></p>",
                _("ACL-Datei zuletzt"),
                _fmt_ts(acl.get("acl_mtime")),
            )
        )

    lines.append(
        format_html(
            '<p><a class="button" href="{}">{}</a> '
            '<a class="button" href="{}">{}</a></p>',
            overview_url,
            _("MQTT-Übersicht"),
            logs_url,
            _("iot.log"),
        )
    )

    return format_html("{}" * len(lines), *lines)