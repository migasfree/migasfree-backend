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

import time
from datetime import datetime, timedelta

from dateutil.relativedelta import relativedelta
from django.conf import settings
from django.core.exceptions import ValidationError
from django.shortcuts import get_object_or_404
from django.utils import formats, timezone, translation
from django.utils.translation import gettext as _
from django_redis import get_redis_connection
from drf_spectacular.utils import extend_schema
from rest_framework import permissions, status
from rest_framework.decorators import action, permission_classes
from rest_framework.exceptions import PermissionDenied
from rest_framework.exceptions import ValidationError as DRFValidationError
from rest_framework.response import Response

from ...client.models import Synchronization
from ...core.models import Project
from ...utils import replace_keys
from .. import validators
from .events import (
    MAX_DAILY_BUCKETS,
    MAX_HOURLY_BUCKETS,
    MAX_MONTHLY_BUCKETS,
    MAX_YEARLY_BUCKETS,
    month_year_iter,
)
from .events_project import EventProjectViewSet


def daterange(start_date, end_date):
    # http://stackoverflow.com/questions/1060279/iterating-through-a-range-of-dates-in-python
    for item in range(int((end_date - start_date).days)):
        yield start_date + timedelta(item)


@extend_schema(tags=['stats'])
@permission_classes((permissions.IsAuthenticated,))
class SyncStatsViewSet(EventProjectViewSet):
    serializer_class = None

    def _resolve_sync_scope(self, request, key_suffix):
        raw_project_id = request.query_params.get('project_id')
        try:
            project_id = int(raw_project_id) if raw_project_id not in (None, '') else 0
        except (TypeError, ValueError) as exc:
            raise DRFValidationError({'project_id': _('Invalid project ID.')}) from exc

        user = request.user.userprofile
        if project_id:
            get_object_or_404(Project.objects.scope(user), pk=project_id)
            return project_id, f'migasfree:stats:{project_id}:{key_suffix}'

        if not user.is_view_all():
            raise PermissionDenied(_('Project filter is required for scoped users.'))

        return 0, f'migasfree:stats:{key_suffix}'

    @action(methods=['get'], detail=False)
    def yearly(self, request):
        """
        Returns unique number of synchronized computers
        Params:
            begin int (Y)
            end int (Y)
            project_id int
        """
        try:
            begin = int(request.query_params.get('begin', time.localtime()[0]))
            end = int(request.query_params.get('end', time.localtime()[0] + 1))
        except (TypeError, ValueError) as exc:
            raise DRFValidationError(_('Invalid year parameter.')) from exc

        try:
            validators.validate_year(begin)
            validators.validate_year(end)
        except ValidationError as e:
            return Response(e, status=status.HTTP_404_NOT_FOUND)

        if begin > end:
            begin, end = end, begin
        if end - begin > MAX_YEARLY_BUCKETS:
            raise DRFValidationError(_('Requested year range exceeds maximum allowed (%s).') % MAX_YEARLY_BUCKETS)

        _project_id, key = self._resolve_sync_scope(request, 'years')

        con = get_redis_connection()
        stats = []
        for i in range(begin, end):
            value = con.get(f'{key}:{i:04}')
            stats.append([i, int(value) if value else 0])

        return Response(stats, status=status.HTTP_200_OK)

    @action(methods=['get'], detail=False)
    def monthly(self, request):
        """
        Returns unique number of synchronized computers
        Params:
            begin string (Y-m)
            end string (Y-m)
            project_id int
        """
        fmt = '%Y-%m'
        value_fmt = '%Y-%m-%dT%H:%M:%S'

        end = request.query_params.get('end', '')
        try:
            end = datetime.strptime(end, fmt)
        except ValueError:
            end = timezone.localtime(timezone.now()) + relativedelta(months=1)

        begin = request.query_params.get('begin', '')
        try:
            begin = datetime.strptime(begin, fmt)
        except ValueError:
            begin = end - relativedelta(months=+settings.MONTHLY_RANGE)

        begin += relativedelta(day=1, hour=0, minute=0, second=0, microsecond=0)
        if begin > end:
            begin, end = end, begin
        month_span = (end.year - begin.year) * 12 + (end.month - begin.month)
        if month_span > MAX_MONTHLY_BUCKETS:
            raise DRFValidationError(
                _('Requested date range exceeds maximum allowed months (%s).') % MAX_MONTHLY_BUCKETS
            )

        project_id, key = self._resolve_sync_scope(request, 'months')

        con = get_redis_connection()
        labels = []
        stats = []
        for i in month_year_iter(begin.month, begin.year, end.month, end.year):
            item_date = datetime(i[0], i[1], 1)
            next_item_date = item_date + relativedelta(months=+1)
            value = con.get(f'{key}:{i[0]:04}{i[1]:02}')
            labels.append(f'{i[0]:04}-{i[1]:02}')
            stats.append(
                {
                    'model': Synchronization._meta.model_name,
                    'created_at__gte': time.strftime(value_fmt, item_date.timetuple()),
                    'created_at__lt': time.strftime(value_fmt, next_item_date.timetuple()),
                    'value': int(value) if value else 0,
                    **({'project_id': project_id} if project_id else {}),
                }
            )

        return Response({'x_labels': labels, 'data': {_('Computers'): stats}}, status=status.HTTP_200_OK)

    @action(methods=['get'], detail=False)
    def daily(self, request):
        """
        Returns unique number of synchronized computers
        Params:
            begin string (Y-m-d)
            end string (Y-m-d)
            project_id int
        """

        def day_label(dt):
            date_part = dt.strftime('%Y-%m-%d')
            weekday_part = formats.date_format(dt, 'D')

            return f'{date_part} ({weekday_part})'

        translation.activate(request.LANGUAGE_CODE or 'en')
        now = time.localtime()
        fmt = '%Y-%m-%d'
        value_fmt = '%Y-%m-%dT%H:%M:%S'

        end = request.query_params.get('end', '')
        try:
            end = datetime.strptime(end, fmt)
        except ValueError:
            end = datetime(now[0], now[1], now[2]) + timedelta(days=1)

        begin = request.query_params.get('begin', '')
        try:
            begin = datetime.strptime(begin, fmt)
        except ValueError:
            begin = end - timedelta(days=settings.DAILY_RANGE)

        if begin > end:
            begin, end = end, begin
        if (end - begin).days > MAX_DAILY_BUCKETS:
            raise DRFValidationError(_('Requested date range exceeds maximum allowed days (%s).') % MAX_DAILY_BUCKETS)

        project_id, key = self._resolve_sync_scope(request, 'days')

        con = get_redis_connection()
        labels = []
        stats = []
        for single_date in daterange(begin, end):
            next_item_date = single_date + timedelta(days=1)
            value = con.get(f'{key}:{time.strftime("%Y%m%d", single_date.timetuple())}')
            labels.append(day_label(single_date))
            stats.append(
                {
                    'model': Synchronization._meta.model_name,
                    'created_at__gte': time.strftime(value_fmt, single_date.timetuple()),
                    'created_at__lt': time.strftime(value_fmt, next_item_date.timetuple()),
                    'value': int(value) if value else 0,
                    **({'project_id': project_id} if project_id else {}),
                }
            )

        return Response({'x_labels': labels, 'data': {_('Computers'): stats}}, status=status.HTTP_200_OK)

    @action(methods=['get'], detail=False)
    def hourly(self, request):
        """
        Returns unique number of synchronized computers
        Params:
            begin string (Y-m-dTH)
            end string (Y-m-dTH)
            project_id int
        """
        now = time.localtime()
        hour = timedelta(hours=1)
        fmt = '%Y-%m-%dT%H'
        human_fmt = '%Y-%m-%d %H:%M'
        value_fmt = '%Y-%m-%dT%H:%M:%S'

        begin = request.query_params.get('begin', '')
        try:
            begin = datetime.strptime(begin, fmt)
        except ValueError:
            begin = datetime(now[0], now[1], now[2], now[3])

        end = request.query_params.get('end', '')
        try:
            end = datetime.strptime(end, fmt)
        except ValueError:
            end = datetime(now[0], now[1], now[2], now[3]) + hour

        if begin > end:
            begin, end = end, begin
        if (end - begin).total_seconds() / 3600 > MAX_HOURLY_BUCKETS:
            raise DRFValidationError(
                _('Requested date range exceeds maximum allowed hours (%s).') % MAX_HOURLY_BUCKETS
            )

        project_id, key = self._resolve_sync_scope(request, 'hours')

        con = get_redis_connection()
        labels = []
        stats = []
        while begin <= end:
            next_item_date = begin + hour
            value = con.get(f'{key}:{begin.strftime("%Y%m%d%H")}')
            labels.append(time.strftime(human_fmt, begin.timetuple()))
            stats.append(
                {
                    'model': Synchronization._meta.model_name,
                    'created_at__gte': time.strftime(value_fmt, begin.timetuple()),
                    'created_at__lt': time.strftime(value_fmt, next_item_date.timetuple()),
                    'value': int(value) if value else 0,
                    **({'project_id': project_id} if project_id else {}),
                }
            )
            begin += hour

        return Response({'x_labels': labels, 'data': {_('Computers'): stats}}, status=status.HTTP_200_OK)

    @action(methods=['get'], detail=False, url_path='project')
    def by_project(self, request):
        return Response(
            {
                'title': _('Synchronizations / Project'),
                'total': Synchronization.objects.scope(request.user.userprofile).count(),
                'data': replace_keys(
                    list(Synchronization.group_by_project(request.user.userprofile)),
                    {'project__name': 'name', 'project__id': 'project_id', 'count': 'value'},
                ),
            },
            status=status.HTTP_200_OK,
        )
