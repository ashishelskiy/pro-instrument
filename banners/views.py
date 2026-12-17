from django.shortcuts import get_object_or_404, render
from django.db.models import F
from django.http import HttpResponseRedirect
from .models import Banner


def banner_click(request, pk):
    """Считает клик и редиректит на целевую страницу баннера."""
    banner = get_object_or_404(Banner, pk=pk, is_active=True)
    Banner.objects.filter(pk=pk).update(clicks_count=F('clicks_count') + 1)
    return HttpResponseRedirect(banner.get_link())


def banner_detail(request, pk):
    """Детальная страница баннера / акции с условиями."""
    banner = get_object_or_404(Banner, pk=pk, is_active=True)
    Banner.objects.filter(pk=pk).update(views_count=F('views_count') + 1)
    return render(request, 'banners/banner_detail.html', {'banner': banner})
