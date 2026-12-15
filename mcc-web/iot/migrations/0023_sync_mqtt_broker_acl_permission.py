# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from django.db import migrations


def grant_permission(apps, schema_editor):
    from django.contrib.auth.models import Group, Permission
    from django.contrib.contenttypes.models import ContentType

    DeviceManagementSettings = apps.get_model("iot", "DeviceManagementSettings")
    ct = ContentType.objects.get_for_model(DeviceManagementSettings)
    perm, _ = Permission.objects.get_or_create(
        codename="sync_mqtt_broker_acl",
        content_type=ct,
        defaults={"name": "MQTT-Broker-ACL synchronisieren"},
    )
    for group_name in ("mcc_operator", "Operatoren"):
        for group in Group.objects.filter(name=group_name):
            group.permissions.add(perm)


def revoke_permission(apps, schema_editor):
    from django.contrib.auth.models import Group, Permission
    from django.contrib.contenttypes.models import ContentType

    DeviceManagementSettings = apps.get_model("iot", "DeviceManagementSettings")
    ct = ContentType.objects.get_for_model(DeviceManagementSettings)
    perm = Permission.objects.filter(
        codename="sync_mqtt_broker_acl",
        content_type=ct,
    ).first()
    if not perm:
        return
    for group in Group.objects.filter(name__in=["mcc_operator", "Operatoren"]):
        group.permissions.remove(perm)


class Migration(migrations.Migration):

    dependencies = [
        ("iot", "0022_device_game_realtime_luanti_target"),
    ]

    operations = [
        migrations.AlterModelOptions(
            name="devicemanagementsettings",
            options={
                "permissions": [
                    ("view_mqtt_diagnostics", "MQTT-Diagnose anzeigen"),
                    ("sync_mqtt_broker_acl", "MQTT-Broker-ACL synchronisieren"),
                ],
                "verbose_name": "Geräteverwaltungs-Einstellungen",
                "verbose_name_plural": "Geräteverwaltungs-Einstellungen",
            },
        ),
        migrations.RunPython(grant_permission, revoke_permission),
    ]
