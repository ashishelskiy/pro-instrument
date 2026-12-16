import time
import urllib.request
import xml.etree.ElementTree as ET
from decimal import Decimal, InvalidOperation

from django.core.management.base import BaseCommand
from django.db import transaction
from django.db.models import Max, Q
from django.utils import timezone

from catalog.models import Product, ProductCertificate, ProductImage

HEADERS = {
    'User-Agent': (
        'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) '
        'AppleWebKit/537.36 (KHTML, like Gecko) '
        'Chrome/124.0.0.0 Safari/537.36'
    ),
}


class Command(BaseCommand):
    help = 'Актуализирует ссылки на фото/документы, цены, остатки и габариты из YML-фида b2b.utake.ru'

    def add_arguments(self, parser):
        parser.add_argument(
            'source', type=str,
            help='Прямая ссылка (https://...) на XML-фид или путь к локальному .xml файлу',
        )
        parser.add_argument(
            '--price-type', choices=['rrc', 'opt', 'skip'], default='rrc',
            help='Какую цену писать в Product.price: rrc (РРЦ, по умолчанию), opt (закупочная) или skip (не трогать)',
        )
        parser.add_argument(
            '--dry-run', action='store_true',
            help='Тестовый запуск без сохранения изменений в БД',
        )

    def handle(self, *args, **options):
        source = options['source']
        price_type = options['price_type']
        dry_run = options['dry_run']

        t0 = time.time()
        self.stdout.write(f'Загружаю XML: {source}...')

        if source.startswith(('http://', 'https://')):
            req = urllib.request.Request(source, headers=HEADERS)
            with urllib.request.urlopen(req, timeout=60) as resp:
                xml_bytes = resp.read()
            root = ET.fromstring(xml_bytes)
        else:
            tree = ET.parse(source)
            root = tree.getroot()

        offers = root.findall('.//offer')
        self.stdout.write(f'Найдено предложений в фиде: {len(offers)}\n')

        # Берём только товары не от других поставщиков (исключаем префиксы вроде teh:)
        products_by_article = {}
        duplicate_articles = []
        for p in (
            Product.objects
            .exclude(article='')
            .exclude(external_id__startswith='teh:')
        ):
            key = p.article.strip()
            if key in products_by_article:
                duplicate_articles.append(key)
            products_by_article[key] = p

        self.stdout.write(f'Товаров Utake с артикулом в нашей БД: {len(products_by_article)}')
        if duplicate_articles:
            self.stderr.write(
                f'  Внимание: дубли артикулов в БД ({len(duplicate_articles)}): '
                f'{", ".join(duplicate_articles[:20])}'
                f'{"..." if len(duplicate_articles) > 20 else ""} — '
                f'в фиде будет обновлён только последний из них'
            )

        stats = {
            'updated': 0,
            'not_in_db': 0,
            'no_sku': 0,
            'errors': 0,
        }
        feed_skus = set()

        for idx, offer in enumerate(offers, 1):
            sku = ''
            try:
                sku = (offer.findtext('vendorCode') or '').strip()
                if not sku:
                    stats['no_sku'] += 1
                    continue

                feed_skus.add(sku)

                product = products_by_article.get(sku)
                if not product:
                    stats['not_in_db'] += 1
                    continue

                if not dry_run:
                    self._update_product_from_offer(product, offer, price_type)

                stats['updated'] += 1

            except Exception as exc:
                stats['errors'] += 1
                self.stderr.write(f'  [{idx}] Ошибка sku={sku or "?"}: {exc}')

            if idx % 500 == 0:
                self.stdout.write(
                    f'  Обработано {idx}/{len(offers)} | '
                    f'Обновлено в БД: {stats["updated"]} | '
                    f'Новых (нет в БД): {stats["not_in_db"]}'
                )

        # Считаем и скрываем только товары Utake, пропавшие из фида
        missing_count = 0
        if feed_skus:
            missing_qs = (
                Product.objects
                .exclude(article='')
                .exclude(external_id__startswith='teh:')
                .exclude(article__in=feed_skus)
                .filter(in_stock=True)
            )
            missing_count = missing_qs.count()
            if not dry_run and missing_count:
                missing_qs.update(in_stock=False, updated_at=timezone.now())

        self.stdout.write('\n' + '=' * 55)
        self.stdout.write(self.style.SUCCESS(
            f'Актуализация завершена за {time.time() - t0:.1f}с\n'
            f'  Обновлено товаров в БД:         {stats["updated"]}\n'
            f'  Скрыто (пропали из фида):       {missing_count}\n'
            f'  Новых в фиде (ещё нет в БД):    {stats["not_in_db"]}\n'
            f'  Без артикула в фиде:            {stats["no_sku"]}\n'
            f'  Ошибок:                         {stats["errors"]}'
        ))

    @transaction.atomic
    def _update_product_from_offer(self, product, offer, price_type):
        update_fields = []

        # 1. ID товара у поставщика (с обрезкой до 50 символов)
        ext_id = (offer.get('id') or '').strip()[:50]
        if ext_id and product.external_id != ext_id:
            product.external_id = ext_id
            update_fields.append('external_id')

        # 2. Наличие и остаток
        available = offer.get('available', 'true').strip().lower() in ('true', '1', 'yes')
        count_val = self._to_int(offer.findtext('count'))
        new_in_stock = available and (count_val is None or count_val > 0)
        if product.in_stock != new_in_stock:
            product.in_stock = new_in_stock
            update_fields.append('in_stock')

        # 3. Цены (явная логика для rrc и opt)
        if price_type != 'skip':
            if price_type == 'rrc':
                raw_price = offer.findtext('price_rrc') or offer.findtext('price')
            else:
                raw_price = offer.findtext('price')

            new_price = self._to_decimal(raw_price)
            if new_price and new_price > 0 and product.price != new_price:
                product.price = new_price
                update_fields.append('price')

        # 4. Вес (кг -> граммы) и габариты (см)
        weight_kg = self._to_decimal(offer.findtext('weight'))
        if weight_kg and weight_kg > 0:
            weight_g = int(round(weight_kg * 1000))
            if product.weight != weight_g:
                product.weight = weight_g
                update_fields.append('weight')

        dims = (offer.findtext('dimensions') or '').strip()
        if dims and '/' in dims:
            parts = dims.split('/')
            if len(parts) == 3:
                l_cm = self._to_cm(parts[0])
                w_cm = self._to_cm(parts[1])
                h_cm = self._to_cm(parts[2])
                if l_cm is not None and product.length != l_cm:
                    product.length = l_cm
                    update_fields.append('length')
                if w_cm is not None and product.width != w_cm:
                    product.width = w_cm
                    update_fields.append('width')
                if h_cm is not None and product.height != h_cm:
                    product.height = h_cm
                    update_fields.append('height')

        # 5. Картинки (<picture>) без дублей и с сохранением скачанных файлов
        self._sync_images(product, offer, update_fields)

        if update_fields:
            update_fields.append('updated_at')
            product.save(update_fields=update_fields)

        # 6. Документы из <param> с дедупликацией по (name, url) и сохранением скачанных PDF
        self._sync_certificates(product, offer)

    # ---------- Картинки ----------

    def _sync_images(self, product, offer, update_fields):
        raw_pictures = [
            (pic.text or '').strip()
            for pic in offer.findall('picture')
            if (pic.text or '').strip()
        ]
        pictures = list(dict.fromkeys(raw_pictures))
        if not pictures:
            return

        # product.image_url — первая картинка фида (обрезанная)
        first_url = pictures[0][:1000]
        if product.image_url != first_url:
            product.image_url = first_url
            update_fields.append('image_url')

        existing_qs = ProductImage.objects.filter(product=product)
        old_urls = list(dict.fromkeys(
            existing_qs.order_by('order', 'id').values_list('image_url', flat=True)
        ))

        if old_urls != pictures:
            # Удаляем только те записи, у которых ещё нет локального файла
            existing_qs.filter(Q(image='') | Q(image__isnull=True)).delete()

            # Карта оставшихся (скачанных) записей по URL.
            # Если дубли — берём первую, остальные логируем.
            kept_by_url = {}
            for c in (
                ProductImage.objects.filter(product=product)
                .exclude(image_url='')
                .order_by('order', 'id')
            ):
                if c.image_url in kept_by_url:
                    self.stderr.write(
                        f'  Дубль ProductImage url={c.image_url} '
                        f'у товара {product.article or product.pk} — оставлен первый'
                    )
                    continue
                kept_by_url[c.image_url] = c

            # Обновляем order у скачанных по позиции в фиде (файл не трогаем)
            for i, url in enumerate(pictures):
                if url in kept_by_url:
                    img = kept_by_url[url]
                    if img.order != i:
                        img.order = i
                        img.save(update_fields=['order'])

            # Новые записи — только для URL, которых нет среди скачанных
            max_order = (
                ProductImage.objects.filter(product=product)
                .aggregate(m=Max('order'))['m']
            )
            start_order = (max_order if max_order is not None else -1) + 1

            new_images = [
                ProductImage(
                    product=product,
                    image_url=url[:1000],
                    is_main=False,
                    order=start_order + i,
                )
                for i, url in enumerate(pictures)
                if url not in kept_by_url
            ]
            if new_images:
                ProductImage.objects.bulk_create(new_images)

        # Пересчитываем is_main всегда, когда есть картинки в фиде
        self._recalculate_main_image(product, pictures[0])

    def _recalculate_main_image(self, product, first_url):
        all_imgs = list(
            ProductImage.objects.filter(product=product).order_by('order', 'id')
        )
        if not all_imgs:
            return
        main_img = next(
            (img for img in all_imgs if img.image_url == first_url),
            all_imgs[0],
        )
        ProductImage.objects.filter(
            product=product, is_main=True
        ).exclude(id=main_img.id).update(is_main=False)
        if not main_img.is_main:
            main_img.is_main = True
            main_img.save(update_fields=['is_main'])

    # ---------- Документы ----------

    def _sync_certificates(self, product, offer):
        raw_docs_list = []
        for param in offer.findall('param'):
            p_name = (param.get('name') or '').strip()
            p_val = (param.text or '').strip()
            if p_val.startswith(('http://', 'https://')):
                raw_docs_list.append(((p_name or 'Документ')[:255], p_val[:500]))
        raw_docs = list(dict.fromkeys(raw_docs_list))
        if not raw_docs:
            return

        existing_certs = ProductCertificate.objects.filter(product=product)
        old_docs = list(dict.fromkeys(
            existing_certs.order_by('sort_order', 'id').values_list('name', 'url')
        ))
        if old_docs == raw_docs:
            return

        # Удаляем только те записи, у которых ещё нет локального файла
        existing_certs.filter(Q(file='') | Q(file__isnull=True)).delete()

        # Карта оставшихся (скачанных) записей по URL
        kept_by_url = {}
        for c in (
            ProductCertificate.objects.filter(product=product)
            .exclude(url='')
            .order_by('sort_order', 'id')
        ):
            if c.url in kept_by_url:
                self.stderr.write(
                    f'  Дубль ProductCertificate url={c.url} '
                    f'у товара {product.article or product.pk} — оставлен первый'
                )
                continue
            kept_by_url[c.url] = c

        # Обновляем имя и sort_order у скачанных по позиции в фиде (файл не трогаем)
        for i, (name, url) in enumerate(raw_docs):
            if url in kept_by_url:
                cert = kept_by_url[url]
                changed = []
                if cert.name != name:
                    cert.name = name
                    changed.append('name')
                if cert.sort_order != i:
                    cert.sort_order = i
                    changed.append('sort_order')
                if changed:
                    cert.save(update_fields=changed)

        # Новые записи — только для URL, которых нет среди скачанных
        max_doc_order = (
            ProductCertificate.objects.filter(product=product)
            .aggregate(m=Max('sort_order'))['m']
        )
        start_doc = (max_doc_order if max_doc_order is not None else -1) + 1

        new_certs = [
            ProductCertificate(
                product=product,
                name=name,
                url=url,
                sort_order=start_doc + i,
            )
            for i, (name, url) in enumerate(raw_docs)
            if url not in kept_by_url
        ]
        if new_certs:
            ProductCertificate.objects.bulk_create(new_certs)

    # ---------- Парсеры ----------

    @staticmethod
    def _to_decimal(val):
        if not val:
            return None
        try:
            return Decimal(str(val).strip().replace(',', '.'))
        except (InvalidOperation, ValueError):
            return None

    @staticmethod
    def _to_int(val):
        if not val:
            return None
        try:
            return int(float(str(val).strip()))
        except (ValueError, TypeError, OverflowError):
            return None

    @staticmethod
    def _to_cm(val):
        try:
            num = float(str(val).strip().replace(',', '.'))
            return int(round(num)) if num >= 0 else None
        except (ValueError, TypeError, OverflowError):
            return None