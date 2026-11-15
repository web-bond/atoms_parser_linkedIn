import json
from pathlib import Path

from django.core.management.base import BaseCommand
from django.db import transaction

from jobs.models import Country, GeoRegion

DATA_DIR = Path(__file__).resolve().parents[2] / "data"


class Command(BaseCommand):
    help = "Load countries and US states with LinkedIn geoIds (idempotent)."

    @transaction.atomic
    def handle(self, *args, **options):
        countries = json.loads((DATA_DIR / "countries.json").read_text())
        for c in countries:
            Country.objects.update_or_create(code=c["code"], defaults={"name": c["name"], "geo_id": c["geo_id"]})

        usa = Country.objects.get(code="US")
        states = json.loads((DATA_DIR / "us_states.json").read_text())
        for s in states:
            GeoRegion.objects.update_or_create(geo_id=s["geo_id"], defaults={"country": usa, "name": s["name"]})

        self.stdout.write(self.style.SUCCESS(f"Countries: {len(countries)}, US regions: {len(states)}"))
