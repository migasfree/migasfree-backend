# Copyright (c) 2019-2026 Jose Antonio Chavarría <jachavar@gmail.com>
# Copyright (c) 2019-2026 Alberto Gacías <alberto@migasfree.org>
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

import graphene
from graphene_django import DjangoObjectType

from migasfree.core.models import Deployment, Domain, Platform, Project, Schedule
from migasfree.core.schema.deployment import DeploymentType, DomainType, ScheduleType
from migasfree.core.schema.project import ProjectType
from migasfree.schema_auth import get_authorized_user


class PlatformType(DjangoObjectType):
    class Meta:
        model = Platform
        fields = ('id', 'name')


class Query:
    all_platforms = graphene.List(PlatformType)
    all_projects = graphene.List(ProjectType)
    project = graphene.Field(ProjectType, id=graphene.ID())
    deployment = graphene.Field(DeploymentType, id=graphene.ID())
    all_deployments = graphene.List(DeploymentType)
    all_schedules = graphene.List(ScheduleType)
    all_domains = graphene.List(DomainType)

    def resolve_all_platforms(self, info, **kwargs):
        return Platform.objects.scope(get_authorized_user(info, 'core.view_platform'))

    def resolve_all_projects(self, info, **kwargs):
        return Project.objects.scope(get_authorized_user(info, 'core.view_project')).select_related('platform')

    def resolve_project(self, info, id):
        return Project.objects.scope(get_authorized_user(info, 'core.view_project')).get(pk=id)

    def resolve_deployment(self, info, id):
        return Deployment.objects.scope(get_authorized_user(info, 'core.view_deployment')).get(pk=id)

    def resolve_all_deployments(self, info, **kwargs):
        return Deployment.objects.scope(get_authorized_user(info, 'core.view_deployment')).select_related(
            'project', 'schedule', 'domain'
        )

    def resolve_all_schedules(self, info, **kwargs):
        get_authorized_user(info, 'core.view_schedule')
        return Schedule.objects.all()

    def resolve_all_domains(self, info, **kwargs):
        user = get_authorized_user(info, 'core.view_domain')
        if user.is_superuser or user.is_view_all():
            return Domain.objects.all()
        return user.domains.all()
