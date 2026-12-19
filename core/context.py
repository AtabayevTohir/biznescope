def business(request):
    b = None
    count = 0
    if request.user.is_authenticated:
        b = getattr(request.user, "business", None)
        if b:
            count = b.recommendations.filter(is_done=False, priority__lte=2).count()
    return {"current_business": b, "rec_count": count}
