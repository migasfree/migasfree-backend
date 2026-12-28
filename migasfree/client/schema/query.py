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

from migasfree.client.models import Computer, Error, FaultDefinition
from migasfree.core.models import Package
from migasfree.schema_auth import get_authorized_user

from .computer import ComputerType
from .error import ErrorType
from .fault import FaultDefinitionType
from .software import PackageType


class Query:
    all_computers = graphene.List(ComputerType)
    all_errors = graphene.List(ErrorType)
    computer = graphene.Field(ComputerType, id=graphene.ID())

    all_packages = graphene.List(PackageType)
    all_fault_definitions = graphene.List(FaultDefinitionType)

    def resolve_all_computers(self, info, **kwargs):
        return Computer.objects.scope(get_authorized_user(info, 'client.view_computer'))

    def resolve_all_errors(self, info, **kwargs):
        return Error.objects.scope(get_authorized_user(info, 'client.view_error')).select_related('computer')

    def resolve_computer(self, info, id):
        return Computer.objects.scope(get_authorized_user(info, 'client.view_computer')).get(pk=id)

    def resolve_all_packages(self, info, **kwargs):
        return Package.objects.scope(get_authorized_user(info, 'core.view_package'))

    def resolve_all_fault_definitions(self, info, **kwargs):
        return FaultDefinition.objects.scope(get_authorized_user(info, 'client.view_faultdefinition'))
