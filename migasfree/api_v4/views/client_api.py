import json
import logging
import os
import tempfile

from django.conf import settings
from django.core.cache import cache
from django.core.exceptions import PermissionDenied
from django.http import HttpResponse
from django.utils.translation import gettext as _
from django.views.decorators.csrf import csrf_exempt

from ...client.models import Error, Notification
from ...core.mixins import SafeConnectionMixin
from ...utils import get_client_ip, read_file, safe_join, uuid_validate
from .. import errmfs
from ..api import (
    create_repositories_of_packageset,
    get_computer,
    get_computer_software,
    get_computer_tags,
    get_key_packager,
    get_properties,
    register_computer,
    return_message,
    save_request_file,
    set_computer_tags,
    upload_computer_errors,
    upload_computer_faults,
    upload_computer_hardware,
    upload_computer_info,
    upload_computer_message,
    upload_computer_software_base,
    upload_computer_software_base_diff,
    upload_computer_software_history,
    upload_devices_changes,
    upload_server_package,
    upload_server_set,
)
from ..secure import unwrap, wrap

logger = logging.getLogger('migasfree')


def is_register_rate_limited(ip, command):
    """
    Check if IP has exceeded rate limit for registration commands (atomic).

    Returns True if rate limited, False otherwise.
    """
    key = f'api_v4_register_{ip}_{command}'
    added = cache.add(key, 1, settings.API_V4_REGISTER_RATE_LIMIT_WINDOW)
    if added:
        return False

    try:
        attempts = cache.incr(key)
    except ValueError:
        cache.set(key, 1, settings.API_V4_REGISTER_RATE_LIMIT_WINDOW)
        return False

    return attempts > settings.API_V4_REGISTER_RATE_LIMIT_MAX


# USING USERNAME AND PASSWORD ONLY (WITHOUT KEYS PAIR)
API_REGISTER = {
    'register_computer': register_computer,
    'get_key_packager': get_key_packager,
}

# USING "PACKAGER" KEYS PAIR
API_PACKAGER = {
    'upload_server_package': upload_server_package,
    'upload_server_set': upload_server_set,
    'create_repositories_of_packageset': create_repositories_of_packageset,
}

# USING "PROJECT" KEYS
API_PROJECT = {
    'upload_computer_message': upload_computer_message,
    'get_properties': get_properties,
    'upload_computer_info': upload_computer_info,
    'upload_computer_faults': upload_computer_faults,
    'upload_computer_hardware': upload_computer_hardware,
    'upload_computer_software_base_diff': upload_computer_software_base_diff,
    'upload_computer_software_base': upload_computer_software_base,
    'upload_computer_software_history': upload_computer_software_history,
    'get_computer_software': get_computer_software,
    'upload_computer_errors': upload_computer_errors,
    'upload_devices_changes': upload_devices_changes,
    'set_computer_tags': set_computer_tags,
    'get_computer_tags': get_computer_tags,
}


def check_tmp_path():
    if not os.path.exists(settings.MIGASFREE_TMP_DIR):
        try:
            os.makedirs(settings.MIGASFREE_TMP_DIR, 0o700)
        except OSError:
            return False

    return True


def _sanitize_log_value(value):
    return str(value).replace('\r', '').replace('\n', '')


def wrap_command_result(filename, result):
    wrap(filename, result)
    try:
        return read_file(filename)
    finally:
        if os.path.exists(filename):
            os.remove(filename)


def get_msg_info(text):
    slices = text.split('.')
    if len(slices) == 2:  # COMPATIBILITY WITHOUT UUID
        name, command = slices
        uuid = name
    else:  # WITH UUID
        name = '.'.join(slices[:-2])
        uuid = uuid_validate(slices[-2]) or name
        command = slices[-1]

    return command, uuid, name


@csrf_exempt
def api_v4(request):
    if not check_tmp_path():
        return HttpResponse(
            return_message('temporal_path_not_created', errmfs.error(errmfs.GENERIC)), content_type='text/plain'
        )

    if request.method != 'POST':
        return HttpResponse(
            return_message('unexpected_get_method', errmfs.error(errmfs.GET_METHOD_NOT_ALLOWED)),
            content_type='text/plain',
        )

    msg = request.FILES.get('message')
    if not msg:
        return HttpResponse(return_message('no_message_file', errmfs.error(errmfs.GENERIC)), content_type='text/plain')

    try:
        safe_join(settings.MIGASFREE_TMP_DIR, msg.name)
    except ValueError:
        return HttpResponse(
            return_message('invalid_file_path', errmfs.error(errmfs.GENERIC)), content_type='text/plain'
        )

    command, uuid, name = get_msg_info(msg.name)
    computer = get_computer(name, uuid)

    with tempfile.TemporaryDirectory(dir=settings.MIGASFREE_TMP_DIR) as tmpdir:
        filename = os.path.join(tmpdir, 'message')
        filename_return = os.path.join(tmpdir, 'return')

        # COMPUTERS
        if command in API_PROJECT:  # IF COMMAND IS BY PROJECT
            if computer:
                try:
                    SafeConnectionMixin().verify_mtls_identity(request, computer.uuid)
                except PermissionDenied:
                    ret = return_message(command, errmfs.error(errmfs.INVALID_SIGNATURE))
                    return HttpResponse(wrap_command_result(filename_return, ret), content_type='text/plain')

                save_request_file(msg, filename)
                data = unwrap(filename, computer.project.slug)
                if 'errmfs' in data:
                    ret = return_message(command, data)

                    if data['errmfs']['code'] == errmfs.INVALID_SIGNATURE:
                        Error.objects.create(
                            computer,
                            computer.project,
                            f'{get_client_ip(request)} - {command} - {errmfs.error_info(errmfs.INVALID_SIGNATURE)}',
                        )
                elif computer.status == 'unsubscribed':
                    Error.objects.create(
                        computer,
                        computer.project,
                        f'{get_client_ip(request)} - {command} - {errmfs.error_info(errmfs.UNSUBSCRIBED_COMPUTER)}',
                    )
                    ret = return_message(command, errmfs.error(errmfs.UNSUBSCRIBED_COMPUTER))
                else:
                    if computer.status == 'available' and command == 'upload_computer_info':
                        Notification.objects.create(
                            _('Computer [%s] with available status, has been synchronized') % computer
                        )
                    handler = API_PROJECT.get(command)
                    if handler:
                        ret = handler(request, name, uuid, computer, data)
                    else:
                        ret = return_message(command, errmfs.error(errmfs.COMMAND_NOT_FOUND))
            else:
                ret = return_message(command, errmfs.error(errmfs.COMPUTER_NOT_FOUND))

            return HttpResponse(wrap_command_result(filename_return, ret), content_type='text/plain')

        # REGISTERS
        # COMMAND NOT USE KEYS PAIR, ONLY USERNAME AND PASSWORD
        elif command in API_REGISTER:
            ip = get_client_ip(request)

            # Rate limiting check
            if is_register_rate_limited(ip, command):
                logger.warning('Rate limited register attempt: ip=%s, command=%s', ip, _sanitize_log_value(command))
                return HttpResponse(
                    json.dumps(return_message(command, errmfs.error(errmfs.GENERIC))),
                    content_type='text/plain',
                    status=429,
                )

            save_request_file(msg, filename)
            username = 'unknown'
            try:
                with open(filename, 'rb') as f:
                    data = json.load(f)[command]

                username = data.get('username', 'unknown')

                handler = API_REGISTER.get(command)
                if handler:
                    ret = handler(request, name, uuid, computer, data)
                    err_code = None
                    if isinstance(ret, dict):
                        payload = ret.get(f'{command}.return')
                        if isinstance(payload, dict) and isinstance(payload.get('errmfs'), dict):
                            err_code = payload['errmfs'].get('code')
                    if err_code not in (None, errmfs.ALL_OK):
                        logger.warning(
                            'Register failed: ip=%s, username=%s, command=%s, computer=%s, code=%s',
                            ip,
                            _sanitize_log_value(username),
                            _sanitize_log_value(command),
                            _sanitize_log_value(name),
                            err_code,
                        )
                    else:
                        logger.info(
                            'Register success: ip=%s, username=%s, command=%s, computer=%s',
                            ip,
                            _sanitize_log_value(username),
                            _sanitize_log_value(command),
                            _sanitize_log_value(name),
                        )
                else:
                    ret = return_message(command, errmfs.error(errmfs.COMMAND_NOT_FOUND))
            except Exception as e:
                logger.warning(
                    'Register failed: ip=%s, username=%s, command=%s, error=%s',
                    ip,
                    _sanitize_log_value(username),
                    _sanitize_log_value(command),
                    _sanitize_log_value(e),
                )
                ret = return_message(command, errmfs.error(errmfs.GENERIC))

            return HttpResponse(json.dumps(ret), content_type='text/plain')

        # PACKAGER
        elif command in API_PACKAGER:
            save_request_file(msg, filename)
            data = unwrap(filename, 'migasfree-packager')
            if 'errmfs' in data:
                ret = data
            else:
                handler = API_PACKAGER.get(command)
                if handler:
                    ret = handler(request, name, uuid, computer, data[command])
                else:
                    ret = return_message(command, errmfs.error(errmfs.COMMAND_NOT_FOUND))

            return HttpResponse(wrap_command_result(filename_return, ret), content_type='text/plain')

        else:
            return HttpResponse(
                return_message(command, errmfs.error(errmfs.COMMAND_NOT_FOUND)), content_type='text/plain'
            )
