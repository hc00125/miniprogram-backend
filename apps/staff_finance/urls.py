from django.urls import path
from . import views

urlpatterns = [
    path('bosses/', views.bosses),
    path('players/', views.players),
    path('player-fines/', views.player_fine),
    path('boss-adjustments/', views.boss_adjustment),
]
