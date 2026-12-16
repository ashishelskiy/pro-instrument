import time
import requests
from django.core.files.base import ContentFile
from django.core.management.base import BaseCommand

from catalog.models import ProductCertificate

HEADERS = {
    'User-Agent': (
        'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) '
        'AppleWebKit/537.36 (KHTML, like Gecko) '
        'Chrome/124.0.0.0 Safari/537.36'
    ),
    'Referer': 'https://utake.ru',
}


class Command(BaseCommand):
    help = 'Аккуратно скачивает PDF-документы с utake.ru / b2b.utake.ru в MEDIA_ROOT/certificates/'

    def add_arguments(self, parser):
        parser.add_argument('--limit', type=int, default=0, help='Ограничить число записей для теста')
        parser.add_argument('--delay', type=float, default=1.0, help='Пауза между запросами в сек (по умолчанию 1.0)')
        parser.add_argument('--only-in-stock', action='store_true', help='Скачать только для товаров в наличии')

    def handle(self, *args, **options):
        limit = options['limit']
        delay = options['delay']
        only_in_stock = options['only_in_stock']

        qs = (
            ProductCertificate.objects
            .select_related('product')
            .filter(file='', url__icontains='utake.ru')
            .order_by('id')
        )
        if only_in_stock:
            qs = qs.filter(product__in_stock=True)
        if limit:
            qs = qs[:limit]

        certs = list(qs)
        total = len(certs)
        self.stdout.write(f'Документов к скачиванию: {total} (пауза {delay}с)\n')

        session = requests.Session()
        session.headers.update(HEADERS)

        t0 = time.time()
        downloaded_cache = {}
        ok_count = 0
        reused_count = 0
        fail_count = 0

        for idx, cert in enumerate(certs, 1):
            url = cert.url.strip()

            if url in downloaded_cache:
                cert.file.name = downloaded_cache[url]
                cert.save(update_fields=['file'])
                reused_count += 1
                continue

            try:
                resp = session.get(url, timeout=(8, 25), allow_redirects=True)
                time.sleep(delay)

                ctype = resp.headers.get('Content-Type', '').lower()
                if resp.status_code == 200 and resp.content and 'text/html' not in ctype:
                    filename = f'cert_{cert.product_id}_{cert.id}.pdf'
                    cert.file.save(filename, ContentFile(resp.content), save=True)
                    downloaded_cache[url] = cert.file.name
                    ok_count += 1
                else:
                    fail_count += 1
                    self.stdout.write(
                        self.style.WARNING(
                            f'  [{idx}/{total}] Пропуск (status={resp.status_code}, type={ctype}): {url}'
                        )
                    )
            except requests.RequestException as exc:
                fail_count += 1
                self.stderr.write(f'  [{idx}/{total}] Ошибка сети для {url}: {exc}')
                time.sleep(delay * 2)

            if idx % 25 == 0 or idx == total:
                self.stdout.write(
                    f'Прогресс {idx}/{total} | Скачано: {ok_count} | '
                    f'Из кэша дублей: {reused_count} | Ошибок: {fail_count} | '
                    f'{time.time() - t0:.1f}с'
                )

        self.stdout.write('\n' + '=' * 55)
        self.stdout.write(self.style.SUCCESS(
            f'Завершено за {time.time() - t0:.1f}с\n'
            f'  Уникальных PDF скачано:          {ok_count}\n'
            f'  Привязано без повторной закачки: {reused_count}\n'
            f'  Ошибок / недоступно:             {fail_count}'
        ))
