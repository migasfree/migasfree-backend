import uuid

import pytest
from celery import states
from django.conf import settings
from django.test import TestCase

from migasfree.client.models import Computer, PackageHistory
from migasfree.client.tasks import SQL_BATCH_SIZE, update_software_inventory, update_software_inventory_raw
from migasfree.core.models import Package, Platform, Project


@pytest.mark.celery(result_backend=settings.CELERY_BROKER_URL)
class TestUpdateSoftwareInventoryTask(TestCase):
    def setUp(self):
        self.platform = Platform.objects.create(name='Linux')
        self.project = Project.objects.create(name='Vitalinux', platform=self.platform, pms='apt', architecture='amd64')
        self.computer = Computer.objects.create(
            project=self.project,
            name='Computer1',
            uuid=str(uuid.uuid4()),
        )

    def test_update_software_inventory_task_existent_computer(self):
        inventory = ['package1_1.0_amd64.deb', 'package2_2.0_amd64.deb']
        result = update_software_inventory.apply(args=(self.computer.id, inventory))

        self.assertEqual(result.status, states.SUCCESS)

    def test_update_software_inventory_task_empty_inventory(self):
        inventory = []
        result = update_software_inventory.apply(args=(self.computer.id, inventory))

        self.assertEqual(result.status, states.SUCCESS)

    def test_update_software_inventory_raw_batches_and_uninstalls(self):
        pkgs = [(f'pkg{i}', '1.0', 'amd64', f'pkg{i}_1.0_amd64.deb') for i in range(SQL_BATCH_SIZE + 5)]
        update_software_inventory_raw(pkgs, self.computer.id, self.project.id)
        self.assertEqual(Package.objects.filter(project=self.project).count(), SQL_BATCH_SIZE + 5)
        self.assertEqual(
            PackageHistory.objects.filter(computer=self.computer, uninstall_date__isnull=True).count(),
            SQL_BATCH_SIZE + 5,
        )

        # Remove first two packages and keep the rest
        update_software_inventory_raw(pkgs[2:], self.computer.id, self.project.id)
        self.assertEqual(
            PackageHistory.objects.filter(computer=self.computer, uninstall_date__isnull=False).count(),
            2,
        )
        self.assertEqual(
            PackageHistory.objects.filter(computer=self.computer, uninstall_date__isnull=True).count(),
            SQL_BATCH_SIZE + 3,
        )
