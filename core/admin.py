from django.contrib import admin

from . import models

for m in [models.Business, models.Product, models.Sale, models.InventoryMovement, models.Expense, models.Forecast,
          models.Recommendation, models.Benchmark, models.PartnerProfile, models.PartnershipRequest,
          models.StockoutDay]:
    admin.site.register(m)
