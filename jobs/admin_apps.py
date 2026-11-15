from django.contrib.admin.apps import AdminConfig


class ParserAdminConfig(AdminConfig):
    default_site = "jobs.admin_site.ParserAdminSite"
