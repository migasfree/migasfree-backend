from unittest.mock import MagicMock, patch

from django.contrib.auth.models import Permission
from rest_framework import status
from rest_framework.test import APITestCase

from migasfree.client.models import Computer
from migasfree.core.models import (
    BasicProperty,
    ClientAttribute,
    Deployment,
    Package,
    PackageSet,
    Platform,
    Project,
    Scope,
    Store,
    UserProfile,
)


class TestScopeIsolationH02(APITestCase):
    def setUp(self):
        self.prop_cid, _ = BasicProperty.objects.get_or_create(prefix='CID', defaults={'name': 'COMPUTER ID'})
        self.platform = Platform.objects.create(name='Linux')
        self.project_a = Project.objects.create(
            name='ScopeProjA', pms='apt', architecture='amd64', platform=self.platform
        )
        self.project_b = Project.objects.create(
            name='ScopeProjB', pms='apt', architecture='amd64', platform=self.platform
        )
        self.store_a = Store.objects.create(name='store-a', project=self.project_a)
        self.store_b = Store.objects.create(name='store-b', project=self.project_b)

        self.comp_a = Computer.objects.create(name='pc-a', uuid='uuid-scope-a', project=self.project_a)
        self.comp_b = Computer.objects.create(name='pc-b', uuid='uuid-scope-b', project=self.project_b)
        self.comp_a.status = 'assigned'
        self.comp_a.save(update_fields=['status'])
        self.comp_b.status = 'assigned'
        self.comp_b.save(update_fields=['status'])

        self.pkg_a = Package.objects.create(
            fullname='pkg-a_1.0_amd64.deb',
            name='pkg-a',
            version='1.0',
            architecture='amd64',
            project=self.project_a,
            store=self.store_a,
        )
        self.pkg_b = Package.objects.create(
            fullname='pkg-b_1.0_amd64.deb',
            name='pkg-b',
            version='1.0',
            architecture='amd64',
            project=self.project_b,
            store=self.store_b,
        )
        self.pset_a = PackageSet.objects.create(name='pset-a', project=self.project_a, store=self.store_a)
        self.deploy_a = Deployment.objects.create(name='deploy-a', project=self.project_a)
        self.deploy_b = Deployment.objects.create(name='deploy-b', project=self.project_b)

        self.user = UserProfile.objects.create(username='scoped_h02', email='scoped_h02@test.com', password='secret')
        attr_a, _ = ClientAttribute.objects.get_or_create(property_att=self.prop_cid, value=str(self.comp_a.id))
        self.comp_a.sync_attributes.add(attr_a)
        scope = Scope.objects.create(name='ScopeA', user=self.user, domain=None)
        scope.included_attributes.add(attr_a)
        self.user.scope_preference = scope
        self.user.save(update_fields=['scope_preference'])

        perms = Permission.objects.filter(
            codename__in=(
                'view_computer',
                'add_computer',
                'change_computer',
                'view_project',
                'add_project',
                'view_package',
                'add_package',
                'view_packageset',
                'add_packageset',
                'view_deployment',
                'add_deployment',
                'view_internalsource',
                'add_internalsource',
                'view_store',
            )
        )
        self.user.user_permissions.add(*perms)
        self.client.force_authenticate(user=self.user)

    def test_relations_and_badge_enforce_scope(self):
        self.assertEqual(
            self.client.get(f'/api/v1/token/computers/{self.comp_b.id}/relations/').status_code,
            status.HTTP_404_NOT_FOUND,
        )
        self.assertEqual(
            self.client.get(f'/api/v1/token/computers/{self.comp_b.id}/badge/').status_code,
            status.HTTP_404_NOT_FOUND,
        )
        self.assertEqual(
            self.client.get(f'/api/v1/token/computers/{self.comp_a.id}/badge/').status_code,
            status.HTTP_200_OK,
        )
        self.assertEqual(
            self.client.get(f'/api/v1/token/projects/{self.project_b.id}/badge/').status_code,
            status.HTTP_404_NOT_FOUND,
        )

    def test_package_orphan_scoped(self):
        resp = self.client.get('/api/v1/token/packages/orphan/')
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        ids = [item['id'] for item in resp.json()]
        self.assertIn(self.pkg_a.id, ids)
        self.assertNotIn(self.pkg_b.id, ids)

    def test_deployment_generating_and_copy_scoped(self):
        mock_redis = MagicMock()
        mock_redis.smembers.return_value = {str(self.deploy_a.id), str(self.deploy_b.id)}
        with patch('migasfree.core.views.token.deployments.get_redis_connection', return_value=mock_redis):
            resp = self.client.get('/api/v1/token/deployments/internal-sources/generating/')
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        ids = [item['id'] for item in resp.json()]
        self.assertIn(self.deploy_a.id, ids)
        self.assertNotIn(self.deploy_b.id, ids)

        copy_resp = self.client.post(
            f'/api/v1/token/deployments/internal-sources/{self.deploy_a.id}/copy/',
            {'project': self.project_b.id},
            format='json',
        )
        self.assertEqual(copy_resp.status_code, status.HTTP_404_NOT_FOUND)

    def test_package_set_copy_rejects_out_of_scope_target(self):
        resp = self.client.post(
            f'/api/v1/token/package-sets/{self.pset_a.id}/copy/',
            {'project': self.project_b.id},
            format='json',
        )
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)

    def test_project_templates_reject_out_of_scope_project(self):
        export_resp = self.client.post(
            '/api/v1/token/projects/templates/export/',
            {'project_id': self.project_b.id},
            format='json',
        )
        self.assertEqual(export_resp.status_code, status.HTTP_404_NOT_FOUND)

        import_resp = self.client.post(
            '/api/v1/token/projects/templates/import/',
            {'template_id': 'debian-12', 'project_id': self.project_b.id},
            format='json',
        )
        self.assertEqual(import_resp.status_code, status.HTTP_404_NOT_FOUND)

    def test_computer_replacement_partial_update_sync_and_delayed_scoped(self):
        rep_resp = self.client.post(
            f'/api/v1/token/computers/{self.comp_a.id}/replacement/',
            {'target': self.comp_b.id},
            format='json',
        )
        self.assertEqual(rep_resp.status_code, status.HTTP_404_NOT_FOUND)

        patch_resp = self.client.patch(
            f'/api/v1/token/computers/{self.comp_b.id}/',
            {'assigned_logical_devices_to_cid': []},
            format='json',
        )
        self.assertEqual(patch_resp.status_code, status.HTTP_404_NOT_FOUND)

        with patch(
            'migasfree.client.views.token.computers.filter_computers_by_date',
            return_value=([self.comp_a.id, self.comp_b.id], None),
        ):
            sync_resp = self.client.get('/api/v1/token/computers/synchronizing/')
            self.assertEqual(sync_resp.status_code, status.HTTP_200_OK)
            sync_ids = [item['id'] for item in sync_resp.json()]
            self.assertEqual(sync_ids, [self.comp_a.id])

            delayed_resp = self.client.get('/api/v1/token/computers/delayed/')
            self.assertEqual(delayed_resp.status_code, status.HTTP_200_OK)
            delayed_ids = [item['id'] for item in delayed_resp.json()]
            self.assertEqual(delayed_ids, [self.comp_a.id])
