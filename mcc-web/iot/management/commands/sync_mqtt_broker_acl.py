# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from __future__ import annotations

import secrets
import subprocess
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand

from iot.models import DeviceConfiguration
from iot.mqtt.topics import topic_prefix


def _passwd_entry_docker(cred_dir: Path, user: str, password: str, *, create: bool) -> None:
    cmd = [
        "docker",
        "run",
        "--rm",
        "-v",
        f"{cred_dir}:/cred",
        "eclipse-mosquitto:2",
        "mosquitto_passwd",
        "-b",
    ]
    if create:
        cmd += ["-c", "/cred/passwd"]
    else:
        cmd.append("/cred/passwd")
    cmd += [user, password]
    subprocess.run(cmd, check=True, capture_output=True)


class Command(BaseCommand):
    help = "Write Mosquitto passwd + ACL for MCC devices (device API key = MQTT password)."

    def handle(self, *args, **options):
        cred_dir = Path(settings.MQTT_CREDENTIALS_DIR)
        cred_dir.mkdir(parents=True, exist_ok=True)
        passwd_path = cred_dir / "passwd"
        acl_path = cred_dir / "acl"

        ingest_user = settings.MQTT_INGEST_USERNAME
        ingest_pass = settings.MQTT_INGEST_PASSWORD or settings.MQTT_PUBLISH_PASSWORD
        if not ingest_pass:
            ingest_pass = secrets.token_urlsafe(24)
            self.stdout.write(
                self.style.WARNING(
                    f"MQTT_INGEST_PASSWORD not set; generated ephemeral ingest password."
                )
            )

        acl_lines: list[str] = []
        acl_lines.append(f"user {ingest_user}")
        acl_lines.append(f"topic readwrite {topic_prefix()}/#")
        acl_lines.append("")

        prefix = topic_prefix()
        device_users: list[tuple[str, str]] = []
        for config in (
            DeviceConfiguration.objects.select_related("device")
            .exclude(device_specific_api_key__isnull=True)
            .exclude(device_specific_api_key="")
        ):
            name = config.device.name
            pwd = config.device_specific_api_key
            if not pwd:
                continue
            device_users.append((name, pwd))
            acl_lines.append(f"user {name}")
            acl_lines.append(f"topic write {prefix}/{name}/distance")
            acl_lines.append(f"topic write {prefix}/{name}/motion")
            acl_lines.append(f"topic read {prefix}/{name}/distance/ack")
            acl_lines.append(f"topic read {prefix}/{name}/velos")
            acl_lines.append("")

        if passwd_path.exists():
            passwd_path.unlink()
        _passwd_entry_docker(cred_dir, ingest_user, ingest_pass, create=True)
        for name, pwd in device_users:
            _passwd_entry_docker(cred_dir, name, pwd, create=False)

        acl_path.write_text("\n".join(acl_lines), encoding="utf-8")
        subprocess.run(
            [
                "docker",
                "run",
                "--rm",
                "-v",
                f"{cred_dir}:/cred",
                "alpine:3.20",
                "chmod",
                "644",
                "/cred/passwd",
                "/cred/acl",
            ],
            check=True,
            capture_output=True,
        )
        self.stdout.write(
            self.style.SUCCESS(
                f"Wrote {passwd_path} ({1 + len(device_users)} users) and {acl_path}"
            )
        )