# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Clear Luanti arena assignments when sim freigabe is revoked."""

from __future__ import annotations

from django.db.models.signals import post_save
from django.dispatch import receiver

from api.models import Cyclist
from iot.models import Device


@receiver(post_save, sender=Cyclist)
def clear_luanti_arena_when_cyclist_sim_revoked(sender, instance: Cyclist, **kwargs):
    if instance.is_arena_sim_allowed:
        return
    from luanti.services.arena_assign import clear_assignments_for_cyclist

    clear_assignments_for_cyclist(instance)


@receiver(post_save, sender=Device)
def clear_luanti_arena_when_device_sim_revoked(sender, instance: Device, **kwargs):
    if instance.is_arena_sim_allowed:
        return
    from luanti.services.arena_assign import clear_assignments_for_device

    clear_assignments_for_device(instance)
