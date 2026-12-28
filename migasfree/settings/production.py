# Copyright (c) 2015-2026 Jose Antonio Chavarría <jachavar@gmail.com>
# Copyright (c) 2015-2026 Alberto Gacías <alberto@migasfree.org>
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program. If not, see <http://www.gnu.org/licenses/>.

import os
from pathlib import Path

from .base import *
from .celery import (  # noqa: F401
    CACHES,
    CELERY_ACCEPT_CONTENT,
    CELERY_BEAT_SCHEDULE,
    CELERY_BROKER_CONNECTION_RETRY_ON_STARTUP,
    CELERY_BROKER_URL,
    CELERY_ENABLE_UTC,
    CELERY_IMPORTS,
    CELERY_RESULT_BACKEND,
    CELERY_RESULT_SERIALIZER,
    CELERY_TASK_DEFAULT_QUEUE,
    CELERY_TASK_SERIALIZER,
    CELERY_TASK_SOFT_TIME_LIMIT,
    CELERY_TASK_TIME_LIMIT,
    CELERY_TIMEZONE,
    CHANNEL_LAYERS,
    REDIS_DB,
    REDIS_HOST,
    REDIS_PORT,
    SESSION_CACHE_ALIAS,
    SESSION_ENGINE,
)
from .functions import secret_key
from .migasfree import (  # noqa: F401
    API_V4_REGISTER_RATE_LIMIT_MAX,
    API_V4_REGISTER_RATE_LIMIT_WINDOW,
    DAILY_RANGE,
    HOURLY_RANGE,
    MAX_FILE_SIZE,
    MIGASFREE_ALERTS_WS_REQUIRE_AUTH,
    MIGASFREE_ALLOW_PROJECT_AUTOCREATE,
    MIGASFREE_APP_DIR,
    MIGASFREE_AUTOREGISTER,
    MIGASFREE_AUTOREGISTER_ALLOWED_NETWORKS,
    MIGASFREE_COMPUTER_SEARCH_FIELDS,
    MIGASFREE_DEFAULT_COMPUTER_STATUS,
    MIGASFREE_EXTERNAL_ACTIONS,
    MIGASFREE_EXTERNAL_TRAILING_PATH,
    MIGASFREE_FQDN,
    MIGASFREE_HELP_DESK,
    MIGASFREE_HW_PERIOD,
    MIGASFREE_INVALID_UUID,
    MIGASFREE_MANAGER_URL,
    MIGASFREE_NOTIFY_CHANGE_IP,
    MIGASFREE_NOTIFY_CHANGE_NAME,
    MIGASFREE_NOTIFY_CHANGE_UUID,
    MIGASFREE_NOTIFY_NEW_COMPUTER,
    MIGASFREE_NUM_PROXIES,
    MIGASFREE_ORGANIZATION,
    MIGASFREE_PACKAGER_PRI_KEY,
    MIGASFREE_PACKAGER_PUB_KEY,
    MIGASFREE_PRIVATE_KEY,
    MIGASFREE_PROGRAMMING_LANGUAGES,
    MIGASFREE_PROJECT_DIR,
    MIGASFREE_PUBLIC_KEY,
    MIGASFREE_REPOSITORY_TRAILING_PATH,
    MIGASFREE_SECONDS_MESSAGE_ALERT,
    MIGASFREE_SECRET_DIR,
    MIGASFREE_SETTINGS_OVERRIDE,
    MIGASFREE_STORE_TRAILING_PATH,
    MIGASFREE_TMP_DIR,
    MIGASFREE_TMP_TRAILING_PATH,
    MONTHLY_RANGE,
)

# production environment
DEBUG = False
TEMPLATES[0]['OPTIONS']['debug'] = DEBUG

ALLOWED_HOSTS = os.environ.get('DJANGO_ALLOWED_HOSTS', 'localhost').split(',')

SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')
USE_X_FORWARDED_HOST = True
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True
CSRF_COOKIE_HTTPONLY = True
SECURE_HSTS_SECONDS = int(os.environ.get('SECURE_HSTS_SECONDS', '0'))

MIGASFREE_PUBLIC_DIR = '/var/lib/migasfree-backend/public'
MIGASFREE_KEYS_DIR = '/var/lib/migasfree-backend/keys'

STATIC_ROOT = '/var/lib/migasfree-backend/static'
MEDIA_ROOT = MIGASFREE_PUBLIC_DIR

SECRET_KEY = secret_key(MIGASFREE_KEYS_DIR)

DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.postgresql_psycopg2',
        'NAME': os.environ.get('POSTGRES_DB', 'migasfree_backend'),
        'USER': os.environ.get('POSTGRES_USER', 'migasfree_backend'),
        'PASSWORD': os.environ.get('POSTGRES_PASSWORD', ''),
        'HOST': os.environ.get('POSTGRES_HOST', ''),
        'PORT': os.environ.get('POSTGRES_PORT', ''),
    }
}

# Load settings overrides from external Python file with strict ownership and permission checks
_overrides_file = Path(MIGASFREE_SETTINGS_OVERRIDE)
if _overrides_file.exists():
    import stat
    import sys

    _open_flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0)
    try:
        _fd = os.open(str(_overrides_file), _open_flags)
    except OSError as _exc:
        sys.stderr.write(
            f'ERROR: Refusing to open settings override file: {_overrides_file} ({_exc})\n'
            f'The settings override has NOT been loaded.\n'
        )
    else:
        try:
            _file_stat = os.fstat(_fd)
            _mode = _file_stat.st_mode
            _uid = _file_stat.st_uid

            _is_regular = stat.S_ISREG(_mode)
            _is_trusted_owner = _uid in (0, os.geteuid())
            _is_writable_by_others = bool(_mode & (stat.S_IWGRP | stat.S_IWOTH))

            if not _is_regular or not _is_trusted_owner or _is_writable_by_others:
                sys.stderr.write(
                    f'ERROR: Insecure ownership or permissions on settings override file: {_overrides_file}\n'
                    f'Owner UID: {_uid}, Mode: {oct(_mode)}\n'
                    f'The settings override has NOT been loaded.\n'
                )
            else:
                with os.fdopen(_fd, 'r', encoding='utf-8') as _fp:
                    _fd = -1
                    _source = _fp.read()

                _mod_namespace = {'__file__': str(_overrides_file), '__name__': 'settings_override'}
                exec(compile(_source, str(_overrides_file), 'exec'), _mod_namespace)

                # Apply only uppercase settings from the override module
                for _key, _value in _mod_namespace.items():
                    if _key.isupper():
                        globals()[_key] = _value

                del _source, _mod_namespace, _key, _value
        finally:
            if _fd >= 0:
                os.close(_fd)

del _overrides_file
