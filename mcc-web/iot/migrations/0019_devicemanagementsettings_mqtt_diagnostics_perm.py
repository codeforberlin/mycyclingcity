# Generated manually for MQTT diagnostics admin permission

from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ("iot", "0018_mqtt_transport_fields"),
    ]

    operations = [
        migrations.AlterModelOptions(
            name="devicemanagementsettings",
            options={
                "permissions": [("view_mqtt_diagnostics", "MQTT-Diagnose anzeigen")],
                "verbose_name": "Geräteverwaltungs-Einstellungen",
                "verbose_name_plural": "Geräteverwaltungs-Einstellungen",
            },
        ),
    ]