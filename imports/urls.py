from django.urls import path

from . import views

app_name = "imports"

urlpatterns = [
    path("upload/", views.upload, name="upload"),
    path("template/", views.standard_template, name="standard_template"),
    path("<uuid:job_id>/", views.results, name="results"),
    path("<uuid:job_id>/analyze/", views.analyze, name="analyze"),
    path("<uuid:job_id>/rows/", views.rows, name="rows"),
    path("<uuid:job_id>/mapping/", views.mapping, name="mapping"),
    path("<uuid:job_id>/standardized/", views.standardized, name="standardized"),
    path("<uuid:job_id>/standardized/rows/", views.standardized_rows, name="standardized_rows"),
]
