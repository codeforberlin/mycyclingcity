# Grant MQTT diagnostics view to operator groups

from django.db import migrations


def grant_permission(apps, schema_editor):
    from django.contrib.auth.models import Group, Permission
    from django.contrib.contenttypes.models import ContentType

    DeviceManagementSettings = apps.get_model("iot", "DeviceManagementSettings")
    ct = ContentType.objects.get_for_model(DeviceManagementSettings)
    perm = Permission.objects.filter(
        codename="view_mqtt_diagnostics",
        content_type=ct,
    ).first()
    if not perm:
        return
    for group_name in ("mcc_operator", "Operatoren"):
        for group in Group.objects.filter(name=group_name):
            group.permissions.add(perm)


def revoke_permission(apps, schema_editor):
    from django.contrib.auth.models import Group, Permission
    from django.contrib.contenttypes.models import ContentType

    DeviceManagementSettings = apps.get_model("iot", "DeviceManagementSettings")
    ct = ContentType.objects.get_for_model(DeviceManagementSettings)
    perm = Permission.objects.filter(
        codename="view_mqtt_diagnostics",
        content_type=ct,
    ).first()
    if not perm:
        return
    for group in Group.objects.filter(name__in=["mcc_operator", "Operatoren"]):
        group.permissions.remove(perm)


class Migration(migrations.Migration):

    dependencies = [
        ("iot", "0019_devicemanagementsettings_mqtt_diagnostics_perm"),
    ]

    operations = [
        migrations.RunPython(grant_permission, revoke_permission),
    ]