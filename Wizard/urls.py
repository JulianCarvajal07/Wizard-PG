from django.urls import path
from . import views

urlpatterns = [
    path("", views.paso1_conexion, name="paso1_conexion"),
    path("snapshot/", views.paso2_snapshot, name="paso2_snapshot"),
    path("backup/", views.paso3_backup, name="paso3_backup"),
    path("backup/estado/", views.paso3_estado_api, name="paso3_estado_api"),
    path("suscripcion/", views.paso4_suscripcion, name="paso4_suscripcion"),
]
