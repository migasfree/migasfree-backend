from django.conf import settings
from django.core.cache import cache
from django.http import Http404, HttpResponse, JsonResponse
from django.template import Context, Template
from drf_spectacular.utils import OpenApiExample, OpenApiTypes, extend_schema
from rest_framework import permissions, status, views
from rest_framework.decorators import permission_classes, throttle_classes
from rest_framework.response import Response
from rest_framework.throttling import AnonRateThrottle, UserRateThrottle

from ...secure import gpg_get_key
from ...utils import get_client_ip, uuid_validate
from .client_api import get_computer

_PUBLIC_RATE_LIMIT_PREFIX = 'api_v4_public'


def _is_public_rate_limited(request, scope):
    rates = settings.REST_FRAMEWORK.get('DEFAULT_THROTTLE_RATES', {})
    rate_str = rates.get(scope)
    if not rate_str:
        return False, None

    num_requests, duration = AnonRateThrottle().parse_rate(rate_str)
    if not num_requests or not duration:
        return False, None

    ip = get_client_ip(request) or 'unknown'
    key = f'{_PUBLIC_RATE_LIMIT_PREFIX}:{scope}:{ip}'
    if cache.add(key, 1, timeout=duration):
        return False, None

    try:
        count = cache.incr(key)
    except ValueError:
        cache.add(key, 1, timeout=duration)
        return False, None

    return count > num_requests, duration


def _too_many_requests(duration):
    response = HttpResponse('Too many requests', status=status.HTTP_429_TOO_MANY_REQUESTS, content_type='text/plain')
    if duration:
        response['Retry-After'] = str(int(duration))
    return response

LABEL_TEMPLATE = """
<html>
    <head>
        <title>{{ search }}</title>
        <style type="text/css">
        body {
            width: 35em;
            height: 10em;
            border: 1px solid #000;
            padding: .5em 1em;
        }
        h2 {
            font-size: 100%;
        }
        h3 {
            text-align: center;
        }
        p {
            border-top: 1px solid #000;
            text-align: center;
        }
        </style>
    </head>
    <body>
        <h1>{{ search }}</h1>
        <h2>{{ uuid }}</h2>
        <h3>Server: {{ server }}</h3>
        <p>{{ helpdesk }}</p>
    </body>
</html>
"""


def _fetch_computer_info(request, uuid=None):
    _uuid = uuid_validate(uuid) if uuid else uuid_validate(request.GET.get('uuid', ''))
    _name = request.GET.get('name', '')
    if _uuid == '':
        _uuid = _name

    computer = get_computer(_name, _uuid)
    if not computer:
        raise Http404

    result = {
        'id': computer.id,
        'uuid': computer.uuid,
        'name': computer.__str__(),
        'helpdesk': settings.MIGASFREE_HELP_DESK,
        'server': settings.MIGASFREE_FQDN or request.get_host(),
        'tags': [f'{tag.property_att.prefix}-{tag.value}' for tag in computer.tags.all()],
        'available_tags': {},
    }
    result['search'] = result[settings.MIGASFREE_COMPUTER_SEARCH_FIELDS[0]]

    return result


def get_computer_info(request, uuid=None):
    limited, duration = _is_public_rate_limited(request, 'anon')
    if limited:
        return _too_many_requests(duration)

    return JsonResponse(_fetch_computer_info(request, uuid))


def computer_label(request, uuid=None):
    """
    To Print a Computer Label
    """
    limited, duration = _is_public_rate_limited(request, 'anon')
    if limited:
        return _too_many_requests(duration)

    if not uuid:
        uuid = request.GET.get('uuid', '')

    computer_info = _fetch_computer_info(request, uuid)

    template = Template(LABEL_TEMPLATE)
    context = Context(computer_info)

    return HttpResponse(template.render(context))


def get_key_repositories(request):
    """
    Returns the repositories public key
    """
    limited, duration = _is_public_rate_limited(request, 'project_keys')
    if limited:
        return _too_many_requests(duration)

    return HttpResponse(gpg_get_key('migasfree-repository'), content_type='text/plain')


@permission_classes((permissions.AllowAny,))
class RepositoriesUrlTemplateView(views.APIView):
    serializer_class = None

    @extend_schema(
        description='Returns the repositories URL template (compatibility for migasfree-client <= 4.16)',
        responses={status.HTTP_200_OK: OpenApiTypes.STR},
        examples=[
            OpenApiExample(
                name='successfully response',
                value=f'http://<server>{settings.MEDIA_URL}<project>/{settings.MIGASFREE_REPOSITORY_TRAILING_PATH}',
                response_only=True,
            ),
        ],
        tags=['public'],
    )
    def post(self, request):
        protocol = 'https' if request.is_secure() else 'http'

        return Response(
            f'{protocol}://{{server}}{settings.MEDIA_URL}{{project}}/{settings.MIGASFREE_REPOSITORY_TRAILING_PATH}',
            content_type='text/plain',
        )


@permission_classes((permissions.AllowAny,))
@throttle_classes([UserRateThrottle])
class ServerInfoView(views.APIView):
    def post(self, request):
        """
        Returns server info
        """
        from ... import __author__, __contact__, __homepage__, __version__

        info = {
            'version': __version__,
            'author': __author__,
            'contact': __contact__,
            'homepage': __homepage__,
            'organization': settings.MIGASFREE_ORGANIZATION,
        }

        return Response(info)
