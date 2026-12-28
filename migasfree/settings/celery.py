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
import ssl
from datetime import timedelta
from urllib.parse import quote

from celery.schedules import crontab

REDIS_HOST = os.getenv('REDIS_HOST', 'localhost')
REDIS_PORT = int(os.getenv('REDIS_PORT', '6379'))
REDIS_DB = int(os.getenv('REDIS_DB', '0'))
REDIS_PASSWORD = os.getenv('REDIS_PASSWORD', '')
REDIS_USE_TLS = os.getenv('REDIS_USE_TLS', '').strip().lower() in ('1', 'true', 'yes')

_redis_scheme = 'rediss' if REDIS_USE_TLS else 'redis'
_redis_auth = f':{quote(REDIS_PASSWORD, safe="")}@' if REDIS_PASSWORD else ''

CELERY_BROKER_URL = f'{_redis_scheme}://{_redis_auth}{REDIS_HOST}:{REDIS_PORT}/{REDIS_DB}'
if REDIS_USE_TLS:
    CELERY_BROKER_USE_SSL = {'ssl_cert_reqs': ssl.CERT_REQUIRED}
    CELERY_REDIS_BACKEND_USE_SSL = {'ssl_cert_reqs': ssl.CERT_REQUIRED}

CELERY_ENABLE_UTC = True
CELERY_TIMEZONE = 'Europe/Madrid'
CELERY_ACCEPT_CONTENT = ['json']
CELERY_TASK_SERIALIZER = 'json'
CELERY_RESULT_SERIALIZER = 'json'
CELERY_TASK_DEFAULT_QUEUE = 'default'
CELERY_RESULT_BACKEND = CELERY_BROKER_URL

CELERY_BROKER_CONNECTION_RETRY_ON_STARTUP = True

CELERY_TASK_SOFT_TIME_LIMIT = 120  # sigterm after 2 minutes
CELERY_TASK_TIME_LIMIT = 300  # sigkill after 5 minutes

CELERY_IMPORTS = (
    'migasfree.stats.tasks',
    'migasfree.core.tasks',
    'migasfree.core.pms.tasks',
    'migasfree.client.tasks',
    'migasfree.hardware.tasks',
)
CELERY_BEAT_SCHEDULE = {
    'alerts': {
        'task': 'migasfree.stats.tasks.alerts',
        'schedule': timedelta(seconds=10),
        'options': {'expires': 8},
    },
    'computers_deployments': {
        'task': 'migasfree.stats.tasks.computers_deployments',
        'schedule': crontab(hour=0, minute=1),
    },
    'update_deployment_start_date': {
        'task': 'migasfree.core.tasks.update_deployment_start_date',
        'schedule': crontab(hour=0, minute=0),
    },
    'remove_orphan_files_from_external_deployments': {
        'task': 'migasfree.core.tasks.remove_orphan_files_from_external_deployments',
        'schedule': crontab(hour=1, minute=0, day_of_week=6),  # at Sunday
    },
    'process_notification_queue': {
        'task': 'migasfree.core.tasks.process_notification_queue',
        'schedule': crontab(minute='*'),
    },
    'purge_orphan_attributes': {
        'task': 'migasfree.core.tasks.purge_orphan_attributes',
        'schedule': crontab(hour=3, minute=0, day_of_week=6),  # Sunday at 03:00
    },
}

_channel_host = {
    'host': REDIS_HOST,
    'port': REDIS_PORT,
    'socket_timeout': None,
    'socket_connect_timeout': 5,
}
if REDIS_PASSWORD:
    _channel_host['password'] = REDIS_PASSWORD
if REDIS_USE_TLS:
    _channel_host['ssl'] = True

CHANNEL_LAYERS = {
    'default': {
        'BACKEND': 'channels_redis.core.RedisChannelLayer',
        'CONFIG': {
            'hosts': [_channel_host],
        },
    }
}

# django-redis
CACHES = {
    'default': {
        'BACKEND': 'django_redis.cache.RedisCache',
        'LOCATION': CELERY_BROKER_URL,
        'OPTIONS': {
            'CLIENT_CLASS': 'django_redis.client.DefaultClient',
        },
    }
}
SESSION_ENGINE = 'django.contrib.sessions.backends.cache'
SESSION_CACHE_ALIAS = 'default'
