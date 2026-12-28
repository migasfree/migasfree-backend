# Copyright (c) 2026 Jose Antonio Chavarría <jachavar@gmail.com>
# Copyright (c) 2026 Alberto Gacías <alberto@migasfree.org>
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

from migasfree.client.models import Computer
from migasfree.core.schema import AttributeType
from migasfree.device.schema import LogicalDeviceType
from migasfree.hardware.models import Node
from migasfree.hardware.schema import HardwareNodeType
from migasfree.schema_auth import get_authorized_user

from .error import ErrorType
from .fault import FaultType
from .software import PackageHistoryType


class ComputerType(DjangoObjectType):
    devices = graphene.List(LogicalDeviceType)
    software_history = graphene.List(PackageHistoryType)
    faults = graphene.List(FaultType)
    errors = graphene.List(ErrorType)
    attributes = graphene.List(AttributeType)
    tags = graphene.List(AttributeType)
    hardware = graphene.Field(HardwareNodeType)

    class Meta:
        model = Computer
        fields = (
            'id',
            'uuid',
            'status',
            'name',
            'fqdn',
            'project',
            'created_at',
            'updated_at',
            'ip_address',
            'forwarded_ip_address',
            'default_logical_device',
            'last_hardware_capture',
            'sync_start_date',
            'sync_end_date',
            'product',
            'machine',
            'cpu',
            'ram',
            'storage',
            'disks',
            'mac_address',
            'comment',
        )

    def resolve_devices(self, info):
        get_authorized_user(info, 'device.view_logical')
        return self.logical_devices()

    def resolve_software_history(self, info):
        get_authorized_user(info, 'client.view_packagehistory')
        return self.packagehistory_set.all()

    def resolve_faults(self, info):
        get_authorized_user(info, 'client.view_fault')
        return self.fault_set.all()

    def resolve_errors(self, info):
        get_authorized_user(info, 'client.view_error')
        return self.error_set.all()

    def resolve_attributes(self, info):
        get_authorized_user(info, 'core.view_attribute')
        return self.sync_attributes.all()

    def resolve_tags(self, info):
        get_authorized_user(info, 'core.view_attribute')
        return self.tags.all()

    def resolve_hardware(self, info):
        get_authorized_user(info, 'hardware.view_node')
        return Node.objects.filter(computer=self, parent=None).first()
