# Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# @file    urls.py
# @author  Roland Rutz
# @note    This code was developed with the assistance of AI (LLMs).

#
"""
Project: MyCyclingCity
Generation: AI-based

URL configuration for ranking app.
"""

from django.urls import path
from . import views

app_name = 'ranking'

urlpatterns = [
    path('', views.ranking_page, name='ranking_page'),
    path('kiosk/', views.ranking_page, {'kiosk': True}, name='ranking_kiosk'),
    path('chart-data/', views.ranking_chart_data, name='ranking_chart_data'),
]


