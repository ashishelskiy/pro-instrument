document.addEventListener('DOMContentLoaded', function () {
    // Задержка нужна только для админки Django
    setTimeout(function () {
        function formatPhone(value) {
            let digits = value.replace(/\D/g, '');
            if (!digits) return '';
            if (digits[0] === '8' || digits[0] === '7') {
                digits = digits.slice(1);
            }
            digits = digits.slice(0, 10);

            let result = '+7';
            if (digits.length > 0) result += ' (' + digits.slice(0, 3);
            if (digits.length > 3) result += ') ' + digits.slice(3, 6);
            if (digits.length > 6) result += '-' + digits.slice(6, 8);
            if (digits.length > 8) result += '-' + digits.slice(8, 10);
            return result;
        }

        document.querySelectorAll('input[type="tel"], input[name="phone"]').forEach(phoneInput => {
            if (phoneInput.dataset.maskInitialized) return;
            phoneInput.dataset.maskInitialized = 'true';

            phoneInput.addEventListener('input', function (e) {
                const pos = e.target.selectionStart;
                const prevLen = e.target.value.length;
                e.target.value = formatPhone(e.target.value);
                const diff = e.target.value.length - prevLen;
                e.target.setSelectionRange(Math.max(0, pos + diff), Math.max(0, pos + diff));
            });

            phoneInput.addEventListener('focus', function () {
                if (!this.value) this.value = '+7 (';
            });

            phoneInput.addEventListener('blur', function () {
                if (this.value === '+7 (' || this.value === '+7') this.value = '';
            });

            if (phoneInput.value) {
                phoneInput.value = formatPhone(phoneInput.value);
            }
        });
    }, 100);
});