document.addEventListener('DOMContentLoaded', () => {
    const nameInput = document.getElementById('id_name');
    if (!nameInput) return;

    const form = nameInput.closest('form');
    const csrfToken = form.querySelector('[name=csrfmiddlewaretoken]')?.value;
    const partyUrl = form.dataset.partyUrl;
    const bankUrl = form.dataset.bankUrl;

    // 0. Перезагрузка формы при ручной смене ООО <-> ИП
    const orgTypeInputs = form.querySelectorAll('[name="org_type"]');
    const getSelectedOrgType = () => form.querySelector('[name="org_type"]:checked')?.value || '';

    orgTypeInputs.forEach(radio => {
        radio.addEventListener('change', function () {
            const url = new URL(window.location.href);
            url.searchParams.set('org_type', this.value);
            window.location.href = url.toString();
        });
    });


    // 1. Автоматическая высота для <textarea> только на мобильных экранах
    function autoResizeTextarea(el) {
        if (!el || el.tagName !== 'TEXTAREA') return;

        if (window.innerWidth <= 768) {
            el.style.overflowY = 'hidden';
            el.style.resize = 'none';
            el.style.height = 'auto';
            el.style.height = el.scrollHeight + 'px';
        } else {
            el.style.height = '';
            el.style.overflowY = '';
            el.style.resize = '';
        }
    }

    const textareas = form.querySelectorAll('textarea');
    textareas.forEach(ta => {
        autoResizeTextarea(ta);
        ta.addEventListener('input', () => autoResizeTextarea(ta));
    });

    window.addEventListener('resize', () => {
        textareas.forEach(ta => autoResizeTextarea(ta));
    });

    // 2. Универсальные подсказки DaData
    function attachSuggest({ fieldName, url, renderItem, onSelect }) {
        const input = form.querySelector(`[name="${fieldName}"]`);
        if (!input || !url) return;

        input.setAttribute('autocomplete', 'one-time-code');

        const floatingParent = input.closest('.form-floating');
        const container = floatingParent || input.parentNode;
        if (!floatingParent) {
            container.style.position = 'relative';
        }

        const list = document.createElement('ul');
        list.className = 'dadata-dropdown';
        list.style.display = 'none';
        container.appendChild(list);

        let timer = null;

        input.addEventListener('input', () => {
            clearTimeout(timer);
            const query = input.value.trim();
            if (query.length < 2) {
                list.style.display = 'none';
                return;
            }

            timer = setTimeout(async () => {
                try {
                    const currentOrgType = getSelectedOrgType();
                    const res = await fetch(url, {
                        method: 'POST',
                        headers: {
                            'Content-Type': 'application/json',
                            'X-CSRFToken': csrfToken,
                        },
                        body: JSON.stringify({
                            query,
                            org_type: currentOrgType,
                        }),
                    });
                    const data = await res.json();
                    const items = data.suggestions || [];

                    list.innerHTML = '';
                    if (!items.length) {
                        list.style.display = 'none';
                        return;
                    }

                    items.forEach(item => {
                        const li = document.createElement('li');
                        li.innerHTML = renderItem(item);
                        li.addEventListener('mousedown', (e) => {
                            e.preventDefault();
                            onSelect(item);
                            list.style.display = 'none';
                        });
                        list.appendChild(li);
                    });
                    list.style.display = 'block';
                } catch (err) {
                    list.style.display = 'none';
                }
            }, 300);
        });

        document.addEventListener('click', (e) => {
            if (!container.contains(e.target)) list.style.display = 'none';
        });
    }

    function setField(fieldName, val) {
        const el = form.querySelector(`[name="${fieldName}"]`);
        if (el) {
            el.value = val || '';
            autoResizeTextarea(el);
        }
    }

    function fillOrganizationFields(item) {
        const d = item.data;
        const isIp = d.type === 'INDIVIDUAL';
        const targetType = isIp ? 'ip' : 'ooo';

        setField('name', d.name?.short_with_opf || item.value);
        setField('inn', d.inn);
        setField('ogrn', d.ogrn);
        setField('kpp', isIp ? '' : d.kpp);
        setField('address', d.address?.unrestricted_value || d.address?.value);
        setField('director', isIp ? '' : d.management?.name);

        const currentType = getSelectedOrgType();
        if (currentType !== targetType) {
            const targetRadio = form.querySelector(`[name="org_type"][value="${targetType}"]`);
            if (targetRadio) {
                sessionStorage.setItem('dadata_pending_fill', JSON.stringify({
                    name: d.name?.short_with_opf || item.value,
                    inn: d.inn || '',
                    ogrn: d.ogrn || '',
                    kpp: isIp ? '' : (d.kpp || ''),
                    address: d.address?.unrestricted_value || d.address?.value || '',
                    director: isIp ? '' : (d.management?.name || ''),
                }));
                targetRadio.checked = true;
                targetRadio.dispatchEvent(new Event('change', { bubbles: true }));
            }
        }
    }

    // Восстановление полей после перезагрузки при смене ООО <-> ИП
    const pending = sessionStorage.getItem('dadata_pending_fill');
    if (pending) {
        sessionStorage.removeItem('dadata_pending_fill');
        try {
            const saved = JSON.parse(pending);
            Object.entries(saved).forEach(([k, v]) => setField(k, v));
        } catch (e) {}
    }

    // Подсказки для Названия и ИНН
    ['name', 'inn'].forEach(fieldName => {
        attachSuggest({
            fieldName,
            url: partyUrl,
            renderItem: (item) => {
                const d = item.data;
                const addr = d.address?.value || '';
                return `<strong>${item.value}</strong>
                        <span class="sub">ИНН ${d.inn} ${d.kpp ? '/ КПП ' + d.kpp : ''} · ${addr}</span>`;
            },
            onSelect: fillOrganizationFields,
        });
    });

    // Подсказки для БИК и Банка
    ['bik', 'bank_name'].forEach(fieldName => {
        attachSuggest({
            fieldName,
            url: bankUrl,
            renderItem: (item) => {
                const d = item.data;
                return `<strong>${item.value}</strong>
                        <span class="sub">БИК ${d.bic} · К/с ${d.correspondent_account || '—'}</span>`;
            },
            onSelect: (item) => {
                const d = item.data;
                setField('bank_name', d.name?.payment || item.value);
                setField('bik', d.bic);
                setField('corr_account', d.correspondent_account);
            },
        });
    });
});
