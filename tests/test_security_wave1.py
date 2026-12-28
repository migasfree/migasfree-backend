import uuid

from django.apps import apps
from django.contrib.auth.models import Group, Permission
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase

from migasfree.app_catalog.models import Application, Category, PackagesByProject
from migasfree.client.models import Computer
from migasfree.core.migrations import __name__ as _core_migrations_pkg  # noqa: F401
from migasfree.core.models import BasicProperty, Platform, Project, UserProfile
from migasfree.device.models import Capability, Connection, Device, Logical, Manufacturer, Model, Type
from migasfree.fixtures import configure_default_users


class TestWave1DefaultDenyAndStrictPerms(APITestCase):
    def setUp(self):
        BasicProperty.objects.get_or_create(prefix='CID', defaults={'name': 'COMPUTER ID'})
        self.platform = Platform.objects.create(name='W1Linux')
        self.project = Project.objects.create(name='W1Proj', pms='apt', architecture='amd64', platform=self.platform)
        self.computer = Computer.objects.create(name='W1PC', project=self.project, uuid=str(uuid.uuid4()))
        self.no_perm_user = UserProfile.objects.create(
            username='w1_noperm', email='noperm@example.com', password='StrongPassword!99', is_staff=False
        )
        self.category = Category.objects.create(name='W1Cat')
        self.app = Application.objects.create(name='W1App', description='desc', category=self.category)
        PackagesByProject.objects.create(application=self.app, project=self.project, packages_to_install='pkg')
        dtype = Type.objects.create(name='W1Type')
        conn = Connection.objects.create(name='W1Conn', device_type=dtype)
        mfr = Manufacturer.objects.create(name='W1Mfr')
        model = Model.objects.create(name='W1Model', manufacturer=mfr, device_type=dtype)
        cap = Capability.objects.create(name='W1Cap')
        self.device = Device.objects.create(name='W1Dev', model=model, connection=conn)
        self.logical = Logical.objects.create(device=self.device, capability=cap)

    def test_public_endpoints_remain_accessible_with_default_deny(self):
        self.assertEqual(self.client.get('/api/v1/public/keys/repositories/').status_code, status.HTTP_200_OK)
        self.assertEqual(self.client.get('/api/v1/public/server/info/').status_code, status.HTTP_200_OK)
        self.assertEqual(self.client.get('/api/schema/').status_code, status.HTTP_200_OK)
        res = self.client.post(
            '/api/v1/public/keys/project/',
            {
                'username': '',
                'password': '',
                'project': 'W1Proj',
                'pms': 'apt',
                'platform': 'W1Linux',
                'architecture': 'amd64',
            },
        )
        self.assertEqual(res.status_code, status.HTTP_200_OK)

    def test_user_without_view_perms_gets_403_on_get(self):
        self.client.force_authenticate(user=self.no_perm_user)
        for url in (
            reverse('userprofile-list'),
            reverse('group-list'),
            reverse('permission-list'),
            reverse('computer-list'),
            reverse('deployment-list'),
            reverse('internalsource-list'),
            reverse('externalsource-list'),
            reverse('singularity-list'),
            reverse('policy-list'),
        ):
            self.assertEqual(self.client.get(url).status_code, status.HTTP_403_FORBIDDEN, msg=url)

    def test_reader_has_proxy_and_singularity_views_but_not_groups_or_permissions(self):
        configure_default_users()
        reader = UserProfile.objects.get(username='reader')
        self.client.force_authenticate(user=reader)

        for url in (
            reverse('computer-list'),
            reverse('deployment-list'),
            reverse('internalsource-list'),
            reverse('externalsource-list'),
            reverse('singularity-list'),
            reverse('serverproperty-list'),
            reverse('clientproperty-list'),
            reverse('serverattribute-list'),
            reverse('clientattribute-list'),
        ):
            self.assertEqual(self.client.get(url).status_code, status.HTTP_200_OK, msg=url)

        self.assertEqual(self.client.get(reverse('group-list')).status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(self.client.get(reverse('permission-list')).status_code, status.HTTP_403_FORBIDDEN)

    def test_migasfree_play_minimal_permissions(self):
        configure_default_users()
        play_user = UserProfile.objects.get(username='migasfree-play')
        self.client.force_authenticate(user=play_user)

        for url in (
            reverse('category-list'),
            f'{reverse("application-available")}?cid={self.computer.pk}',
            reverse('computer-detail', kwargs={'pk': self.computer.pk}),
            reverse('computer-label', kwargs={'pk': self.computer.pk}),
            reverse('computer-devices', kwargs={'pk': self.computer.pk}),
            f'{reverse("device-available")}?cid={self.computer.pk}',
            reverse('device-detail', kwargs={'pk': self.device.pk}),
            reverse('logical-list'),
            reverse('attribute-list'),
        ):
            self.assertEqual(self.client.get(url).status_code, status.HTTP_200_OK, msg=url)

        for url in (
            reverse('userprofile-list'),
            reverse('group-list'),
            reverse('permission-list'),
            reverse('deployment-list'),
        ):
            self.assertEqual(self.client.get(url).status_code, status.HTTP_403_FORBIDDEN, msg=url)

    def test_data_migration_grants_and_revokes_idempotently(self):
        import importlib

        mig = importlib.import_module('migasfree.core.migrations.0012_grant_minimal_view_permissions')
        reader_group, _ = Group.objects.get_or_create(name='Reader')
        reader_group.permissions.clear()
        play_user = UserProfile.objects.create(
            username='migasfree-play', email='play@example.com', password='StrongPassword!99', is_staff=False
        )

        mig.grant_minimal_view_permissions(apps, None)
        mig.grant_minimal_view_permissions(apps, None)  # idempotent

        self.assertTrue(reader_group.permissions.filter(codename='view_singularity').exists())
        self.assertTrue(reader_group.permissions.filter(codename='view_internalsource').exists())
        self.assertFalse(reader_group.permissions.filter(codename='view_group').exists())
        self.assertFalse(reader_group.permissions.filter(codename='view_permission').exists())
        self.assertTrue(play_user.user_permissions.filter(codename='view_computer').exists())
        self.assertTrue(
            Permission.objects.filter(
                user=play_user, content_type__app_label='device', codename='view_logical'
            ).exists()
        )

        mig.revoke_minimal_view_permissions(apps, None)
        self.assertFalse(reader_group.permissions.filter(codename='view_singularity').exists())
        self.assertFalse(play_user.user_permissions.filter(codename='view_computer').exists())
