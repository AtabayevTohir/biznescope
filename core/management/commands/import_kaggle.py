"""Import a Kaggle CSV into a business from the command line.

  python manage.py import_kaggle train.csv --user oilamarket            # Store Item Demand (store 1)
  python manage.py import_kaggle online_retail_II.csv --user stylehouse  # Online Retail II
"""
from django.core.management.base import BaseCommand, CommandError

from core.models import Business
from core.services import forecasting, importers


class Command(BaseCommand):
    help = "Import a CSV (BIZNESCOPE, Kaggle Store Item Demand, or Online Retail II) into a business"

    def add_arguments(self, parser):
        parser.add_argument("path")
        parser.add_argument("--user", required=True, help="username of the business owner")
        parser.add_argument("--store", type=int, default=1, help="store number for Store Item Demand")
        parser.add_argument("--no-shift", action="store_true", help="keep original dates")

    def handle(self, path, user, store, no_shift, **opts):
        b = Business.objects.filter(owner__username=user).first()
        if not b:
            raise CommandError(f"No business for user {user}")
        with open(path, "rb") as f:
            res = importers.import_file(b, f, store_filter=store, shift_to_today=not no_shift)
        self.stdout.write(f"format={res.fmt} read={res.rows_read} imported={res.imported} skipped={res.skipped} "
                          f"new_products={res.products_created} shift_days={res.shift_days}")
        for e in res.errors:
            self.stdout.write(f"  ! {e}")
        if res.imported:
            forecasting.run_forecasts(b)
            self.stdout.write(self.style.SUCCESS("Forecasts recomputed"))
