"""Account purpose is separate from platform roles and App device ownership."""
from app.core.errors import APIError


def account_type(user):
    # Old API clients and unflushed model fixtures retain the historical dual use.
    return getattr(user, 'account_type', None) or 'both'


def require_account_client(user, client_type):
    purpose = account_type(user)
    if client_type not in {'web', 'app'} or purpose not in {client_type, 'both'}:
        message = '该账号用于 App，请在 App 登录' if purpose == 'app' else '该账号用于云平台，请在 Web 登录'
        raise APIError(403, 'ACCOUNT_CLIENT_MISMATCH', message)
