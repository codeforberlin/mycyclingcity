# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

from __future__ import annotations

from django.core.management.base import BaseCommand, CommandError

from iot.mqtt.acl_sync import sync_broker_acl


class Command(BaseCommand):
    help = (
        "Write Mosquitto passwd + ACL for MCC devices (device API key = MQTT password). "
        "Runs as the current process user (no root / no docker password helper)."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--no-reload",
            action="store_true",
            help="Do not send SIGHUP to the mosquitto container after writing files.",
        )

    def handle(self, *args, **options):
        try:
            result = sync_broker_acl(reload_broker=not options["no_reload"])
        except PermissionError as exc:
            raise CommandError(str(exc)) from exc
        except Exception as exc:
            raise CommandError(f"MQTT ACL sync failed: {exc}") from exc

        if result.get("ephemeral_ingest_password"):
            self.stdout.write(
                self.style.WARNING(
                    "MQTT_INGEST_PASSWORD not set; generated ephemeral ingest password."
                )
            )
        self.stdout.write(
            self.style.SUCCESS(
                f"Wrote {result['passwd_path']} ({result['user_count']} users) "
                f"and {result['acl_path']}"
            )
        )
        reload_info = result.get("reload") or {}
        if options["no_reload"]:
            self.stdout.write("Broker reload skipped (--no-reload).")
        elif reload_info.get("ok"):
            self.stdout.write(f"Mosquitto SIGHUP ok ({reload_info.get('container_id')}).")
        elif reload_info.get("skipped"):
            self.stdout.write(
                self.style.WARNING(
                    f"Mosquitto reload skipped: {reload_info.get('error')}. "
                    "Files written; restart mosquitto when convenient."
                )
            )
        else:
            self.stdout.write(
                self.style.WARNING(
                    f"Mosquitto reload failed: {reload_info.get('error')}. "
                    "Files written; restart mosquitto when convenient."
                )
            )
