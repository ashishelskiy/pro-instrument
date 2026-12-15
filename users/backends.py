# users/backends.py
from django.contrib.auth import get_user_model
from django.contrib.auth.backends import ModelBackend


class EmailOrUsernameBackend(ModelBackend):
    """
    Вход по email или username, без учёта регистра.
    Приоритет: сначала email, потом username.
    """

    def authenticate(self, request, username=None, password=None, **kwargs):
        UserModel = get_user_model()
        login_value = (username or kwargs.get('email') or '').strip()
        if not login_value or not password:
            return None

        user = (
            UserModel._default_manager
            .filter(email__iexact=login_value)
            .order_by('id')
            .first()
        ) or (
            UserModel._default_manager
            .filter(username__iexact=login_value)
            .order_by('id')
            .first()
        )

        if user is None:
            UserModel().set_password(password)
            return None

        if user.check_password(password) and self.user_can_authenticate(user):
            return user
        return None
