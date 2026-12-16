import hashlib
import time
from urllib.parse import urlparse

import requests
from django.core.files.base import ContentFile
from django.core.management.base import BaseCommand
from django.db.models import Q

from catalog.models import ProductCertificate

HEADERS = {
    'User-Agent': (
        'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) '
        'AppleWebKit/537.36 (KHTML, like Gecko) '
        'Chrome/124.0.0.0 Safari/537.36'
    ),
}

MAX_FILE_SIZE = 20 * 1024 * 1024  # 20 МБ
MAX_URL_LEN = 500
PDF_MAGIC = b'%PDF'


class Command(BaseCommand):
    help = 'Аккуратно скачивает PDF-документы с utake.ru / b2b.utake.ru в MEDIA_ROOT/certificates/'

    def add_arguments(self, parser):
        parser.add_argument('--limit', type=int, default=0, help='Ограничить число записей для теста')
        parser.add_argument('--delay', type=float, default=1.0, help='Пауза между запросами в сек (по умолчанию 1.0)')
        parser.add_argument('--only-in-stock', action='store_true', help='Скачать только для товаров в наличии')
        parser.add_argument('--dry-run', action='store_true', help='Только показать, что будет скачано, без загрузки')

    def handle(self, *args, **options):
        limit = options['limit']
        delay = options['delay']
        only_in_stock = options['only_in_stock']
        dry_run = options['dry_run']

        qs = (
            ProductCertificate.objects
            .filter(Q(file='') | Q(file__isnull=True), url__icontains='utake.ru')
            .order_by('id')
        )
        if only_in_stock:
            qs = qs.filter(product__in_stock=True)
        if limit:
            qs = qs[:limit]

        certs = list(qs)
        total = len(certs)
        self.stdout.write(
            f'Документов к скачиванию: {total} (пауза {delay}с)'
            f'{" [DRY-RUN]" if dry_run else ""}\n'
        )

        if dry_run:
            for idx, cert in enumerate(certs, 1):
                self.stdout.write(f'  [{idx}/{total}] {cert.url}')
            return

        session = requests.Session()
        session.headers.update(HEADERS)

        t0 = time.time()
        downloaded_cache = {}  # url -> file.name
        ok_count = 0
        reused_count = 0
        fail_count = 0

        with session:
            for idx, cert in enumerate(certs, 1):
                url = cert.url.strip()[:MAX_URL_LEN]
                had_error = False

                try:
                    if url in downloaded_cache:
                        cert.file.name = downloaded_cache[url]
                        cert.save(update_fields=['file'])
                        reused_count += 1
                        continue

                    # Referer — по хосту URL, чтобы не ломать b2b.utake.ru
                    parsed = urlparse(url)
                    referer = (
                        f'{parsed.scheme}://{parsed.netloc}/'
                        if parsed.netloc else 'https://utake.ru'
                    )
                    headers = {'Referer': referer}

                    resp = session.get(
                        url, timeout=(8, 25), allow_redirects=True, headers=headers,
                    )

                    ctype = resp.headers.get('Content-Type', '').lower()
                    if resp.status_code != 200 or not resp.content:
                        fail_count += 1
                        self.stdout.write(self.style.WARNING(
                            f'  [{idx}/{total}] Пропуск (status={resp.status_code}, '
                            f'type={ctype}): {url}'
                        ))
                        continue

                    if not ctype.startswith('application/pdf'):
                        fail_count += 1
                        self.stdout.write(self.style.WARNING(
                            f'  [{idx}/{total}] Не PDF (type={ctype}): {url}'
                        ))
                        continue

                    if not resp.content.startswith(PDF_MAGIC):
                        fail_count += 1
                        self.stdout.write(self.style.WARNING(
                            f'  [{idx}/{total}] Содержимое не похоже на PDF: {url}'
                        ))
                        continue

                    if len(resp.content) > MAX_FILE_SIZE:
                        fail_count += 1
                        self.stdout.write(self.style.WARNING(
                            f'  [{idx}/{total}] Слишком большой файл '
                            f'({len(resp.content)} байт): {url}'
                        ))
                        continue

                    # Имя файла — по хэшу URL, чтобы дубли не привязывались к чужому cert.id
                    url_hash = hashlib.sha1(url.encode('utf-8')).hexdigest()[:12]
                    filename = f'cert_{url_hash}.pdf'

                    cert.file.save(filename, ContentFile(resp.content), save=True)
                    downloaded_cache[url] = cert.file.name
                    ok_count += 1

                except (requests.RequestException, OSError) as exc:
                    fail_count += 1
                    had_error = True
                    self.stderr.write(f'  [{idx}/{total}] Ошибка для {url}: {exc}')

                finally:
                    # Одна пауза на итерацию; при ошибке — двойная
                    time.sleep(delay * 2 if had_error else delay)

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