import hashlib
import time
from urllib.parse import urlparse

import requests
from django.core.files.base import ContentFile
from django.core.management.base import BaseCommand
from django.db.models import Q

from catalog.models import Product, ProductImage

HEADERS = {
    'User-Agent': (
        'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) '
        'AppleWebKit/537.36 (KHTML, like Gecko) '
        'Chrome/124.0.0.0 Safari/537.36'
    ),
}

MAX_FILE_SIZE = 10 * 1024 * 1024  # 10 МБ на картинку
MAX_URL_LEN = 1000

MAGIC = {
    b'\xff\xd8\xff': '.jpg',
    b'\x89PNG\r\n\x1a\n': '.png',
    b'RIFF': '.webp',
    b'GIF87a': '.gif',
    b'GIF89a': '.gif',
}


def detect_ext(content: bytes) -> str:
    for magic, ext in MAGIC.items():
        if content.startswith(magic):
            if ext == '.webp' and content[8:12] != b'WEBP':
                continue
            return ext
    return ''


def candidate_urls(url: str) -> list:
    """Альтернативные URL для фолбэка при 404/не-картинке."""
    urls = [url]
    if 'b2b.utake.ru' in url:
        urls.append(url.replace('b2b.utake.ru', 'utake.ru'))
    if '.970.' in url:
        urls.append(url.replace('.970.', '.750.'))
    elif '.750.' in url:
        urls.append(url.replace('.750.', '.970.'))
    # Убираем дубли, сохраняя порядок
    return list(dict.fromkeys(urls))


class Command(BaseCommand):
    help = 'Скачивает картинки товаров с utake.ru в MEDIA_ROOT/products/ и products/gallery/'

    def add_arguments(self, parser):
        parser.add_argument('--limit', type=int, default=0, help='Ограничить число записей')
        parser.add_argument('--delay', type=float, default=0.5, help='Пауза между запросами, сек')
        parser.add_argument('--only-in-stock', action='store_true', help='Только товары в наличии')
        parser.add_argument('--dry-run', action='store_true', help='Показать, что будет скачано')
        parser.add_argument('--gallery', action='store_true', help='Скачивать галерею (ProductImage), а не главные (Product.image)')
        parser.add_argument('--no-fallback', action='store_true', help='Не пробовать альтернативные URL')

    def handle(self, *args, **options):
        limit = options['limit']
        delay = options['delay']
        only_in_stock = options['only_in_stock']
        dry_run = options['dry_run']
        gallery = options['gallery']
        no_fallback = options['no_fallback']

        if gallery:
            qs = (
                ProductImage.objects
                .filter(Q(image='') | Q(image__isnull=True), image_url__icontains='utake.ru')
                .order_by('id')
            )
            if only_in_stock:
                qs = qs.filter(product__in_stock=True)
            kind = 'галерея'
        else:
            qs = (
                Product.objects
                .filter(Q(image='') | Q(image__isnull=True), image_url__icontains='utake.ru')
                .order_by('id')
            )
            if only_in_stock:
                qs = qs.filter(in_stock=True)
            kind = 'главные'

        if limit:
            qs = qs[:limit]

        items = list(qs)
        total = len(items)
        self.stdout.write(
            f'Картинок к скачиванию ({kind}): {total} (пауза {delay}с)'
            f'{" [DRY-RUN]" if dry_run else ""}\n'
        )

        if dry_run:
            for idx, item in enumerate(items, 1):
                self.stdout.write(f'  [{idx}/{total}] {item.image_url}')
            return

        session = requests.Session()
        session.headers.update(HEADERS)

        t0 = time.time()
        cache = {}  # url -> file.name
        ok = reused = fail = fallback_ok = 0

        with session:
            for idx, item in enumerate(items, 1):
                base_url = (item.image_url or '').strip()[:MAX_URL_LEN]
                had_error = False
                did_request = False

                try:
                    if base_url in cache:
                        item.image.name = cache[base_url]
                        item.save(update_fields=['image'])
                        reused += 1
                        continue

                    candidates = [base_url] if no_fallback else candidate_urls(base_url)
                    used_url = None
                    resp = None

                    for cand in candidates:
                        did_request = True
                        parsed = urlparse(cand)
                        referer = (
                            f'{parsed.scheme}://{parsed.netloc}/'
                            if parsed.netloc else 'https://utake.ru'
                        )
                        r = session.get(
                            cand, timeout=(8, 25), allow_redirects=True,
                            headers={'Referer': referer},
                        )
                        ctype = r.headers.get('Content-Type', '').lower()
                        if r.status_code == 200 and r.content and detect_ext(r.content):
                            resp = r
                            used_url = cand
                            break
                        # не подошёл — пробуем следующий кандидат
                        if cand != candidates[-1]:
                            time.sleep(delay)

                    if resp is None:
                        fail += 1
                        self.stdout.write(self.style.WARNING(
                            f'  [{idx}/{total}] Не скачалось (пробовал {len(candidates)} URL): {base_url}'
                        ))
                        continue

                    ext = detect_ext(resp.content)
                    if len(resp.content) > MAX_FILE_SIZE:
                        fail += 1
                        self.stdout.write(self.style.WARNING(
                            f'  [{idx}/{total}] Слишком большой файл ({len(resp.content)} байт): {used_url}'
                        ))
                        continue

                    if used_url != base_url:
                        fallback_ok += 1
                        self.stdout.write(
                            f'  [{idx}/{total}] Фолбэк сработал: {used_url}'
                        )

                    url_hash = hashlib.sha1(used_url.encode('utf-8')).hexdigest()[:12]
                    filename = f'img_{url_hash}{ext}'
                    item.image.save(filename, ContentFile(resp.content), save=True)
                    # Кэшируем по исходному URL, чтобы дубли не качались повторно
                    cache[base_url] = item.image.name
                    ok += 1

                except (requests.RequestException, OSError) as exc:
                    fail += 1
                    had_error = True
                    self.stderr.write(f'  [{idx}/{total}] Ошибка для {base_url}: {exc}')

                finally:
                    # Пауза только если был реальный сетевой запрос
                    if did_request:
                        time.sleep(delay * 2 if had_error else delay)

                if idx % 50 == 0 or idx == total:
                    self.stdout.write(
                        f'Прогресс {idx}/{total} | Скачано: {ok} | '
                        f'Из кэша: {reused} | Фолбэк: {fallback_ok} | '
                        f'Ошибок: {fail} | {time.time() - t0:.1f}с'
                    )

        self.stdout.write('\n' + '=' * 55)
        self.stdout.write(self.style.SUCCESS(
            f'Завершено за {time.time() - t0:.1f}с\n'
            f'  Уникальных картинок скачано:   {ok}\n'
            f'  Привязано без повторной закачки: {reused}\n'
            f'  Спасено фолбэком:              {fallback_ok}\n'
            f'  Ошибок / недоступно:           {fail}'
        ))