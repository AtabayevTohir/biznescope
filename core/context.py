def business(request):
    b = None
    count = market_count = 0
    if request.user.is_authenticated:
        b = getattr(request.user, "business", None)
        if b:
            count = b.recommendations.filter(is_done=False, priority__lte=2).count()
            from core.services.market import needs_action
            market_count = len(needs_action(b))
    return {"current_business": b, "rec_count": count, "market_count": market_count}
