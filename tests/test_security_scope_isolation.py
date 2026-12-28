from unittest.mock import MagicMock, patch

from django.contrib.auth.models import Permission
from django.test import RequestFactory
from rest_framework import status
from rest_framework.test import APITestCase

from migasfree.api_v4 import errmfs
from migasfree.api_v4.api.tags import set_computer_tags
from migasfree.client.models import Computer
from migasfree.client.views.safe.computer import SafeComputerViewSet
from migasfree.core.models import (
    Attribute,
    BasicProperty,
    ClientAttribute,
    Deployment,
    Domain,
    Package,
    PackageSet,
    Platform,
    Project,
    Property,
    Scope,
    ServerAttribute,
    Store,
    UserProfile,
)
from migasfree.device.models import Capability, Connection, Device, Logical, Manufacturer, Model, Type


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
                'view_serverattribute',
                'change_serverattribute',
                'view_device',
                'add_device',
                'change_device',
                'view_logical',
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

    def test_project_templates_reject_non_superuser(self):
        self.assertEqual(
            self.client.get('/api/v1/token/projects/templates/').status_code,
            status.HTTP_403_FORBIDDEN,
        )
        export_resp = self.client.post(
            '/api/v1/token/projects/templates/export/',
            {'project_id': self.project_b.id},
            format='json',
        )
        self.assertEqual(export_resp.status_code, status.HTTP_403_FORBIDDEN)

        import_resp = self.client.post(
            '/api/v1/token/projects/templates/import/',
            {'template_id': 'debian-12', 'project_id': self.project_b.id},
            format='json',
        )
        self.assertEqual(import_resp.status_code, status.HTTP_403_FORBIDDEN)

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

    def test_server_attribute_computers_get_and_patch_preserve_out_of_scope(self):
        prop = Property.objects.create(name='TagScope', prefix='TSC', sort='server')
        tag = ServerAttribute.objects.create(property_att=prop, value='t1')
        self.comp_a.sync_attributes.add(tag)
        self.comp_b.sync_attributes.add(tag)
        self.comp_b.tags.add(tag)

        get_resp = self.client.get(f'/api/v1/token/tags/{tag.id}/computers/')
        self.assertEqual(get_resp.status_code, status.HTTP_200_OK)
        inflicted_ids = [item['id'] for item in get_resp.json()['inflicted']]
        self.assertIn(self.comp_a.id, inflicted_ids)
        self.assertNotIn(self.comp_b.id, inflicted_ids)

        patch_resp = self.client.patch(
            f'/api/v1/token/tags/{tag.id}/computers/',
            {'computers': [self.comp_a.id]},
            format='json',
        )
        self.assertEqual(patch_resp.status_code, status.HTTP_204_NO_CONTENT)
        self.assertTrue(tag.tags.filter(id=self.comp_a.id).exists())
        self.assertTrue(tag.tags.filter(id=self.comp_b.id).exists())

    def test_device_logical_application_available_and_replacement_enforce_scope(self):
        self.assertEqual(
            self.client.get('/api/v1/token/catalog/apps/available/', {'cid': self.comp_b.id}).status_code,
            status.HTTP_404_NOT_FOUND,
        )
        self.assertEqual(
            self.client.get('/api/v1/token/devices/devices/available/', {'cid': self.comp_b.id}).status_code,
            status.HTTP_404_NOT_FOUND,
        )
        self.assertEqual(
            self.client.get('/api/v1/token/devices/logical/available/', {'cid': self.comp_b.id}).status_code,
            status.HTTP_404_NOT_FOUND,
        )

        # Replacement must reject out-of-scope target device
        dev_type = Type.objects.create(name='PrinterT')
        conn = Connection.objects.create(name='USBT', device_type=dev_type)
        mfr = Manufacturer.objects.create(name='MfrT')
        model = Model.objects.create(name='ModelT', manufacturer=mfr, device_type=dev_type)
        dev_a = Device.objects.create(name='dev-a', model=model, connection=conn)
        dev_b = Device.objects.create(name='dev-b', model=model, connection=conn)
        cap = Capability.objects.create(name='ColorT')
        attr_a = self.comp_a.get_cid_attribute()
        attr_b = self.comp_b.get_cid_attribute()
        dev_a.available_for_attributes.add(attr_a)
        dev_b.available_for_attributes.add(attr_b)
        log_b = Logical.objects.create(device=dev_b, capability=cap)
        log_b.attributes.add(attr_b)

        rep_resp = self.client.post(
            f'/api/v1/token/devices/devices/{dev_a.id}/replacement/',
            {'target': dev_b.id},
            format='json',
        )
        self.assertEqual(rep_resp.status_code, status.HTTP_404_NOT_FOUND)

        patch_resp = self.client.patch(
            f'/api/v1/token/computers/{self.comp_a.id}/',
            {'assigned_logical_devices_to_cid': [log_b.id]},
            format='json',
        )
        self.assertEqual(patch_resp.status_code, status.HTTP_404_NOT_FOUND)

    def test_stats_endpoints_enforce_scope_and_permissions(self):
        # Deployments stats
        self.assertEqual(
            self.client.get(f'/api/v1/token/stats/deployments/{self.deploy_b.id}/computers/assigned/').status_code,
            status.HTTP_404_NOT_FOUND,
        )
        self.assertEqual(
            self.client.get(f'/api/v1/token/stats/deployments/{self.deploy_b.id}/timeline/').status_code,
            status.HTTP_404_NOT_FOUND,
        )
        mock_redis = MagicMock()
        mock_redis.smembers.return_value = {str(self.comp_a.id), str(self.comp_b.id)}
        with patch('migasfree.stats.views.deployments.get_redis_connection', return_value=mock_redis):
            assigned_resp = self.client.get(
                f'/api/v1/token/stats/deployments/{self.deploy_a.id}/computers/assigned/'
            )
            self.assertEqual(assigned_resp.status_code, status.HTTP_200_OK)
            self.assertEqual(assigned_resp.json(), [self.comp_a.id])

        # Syncs, events, computers attributes/count
        self.assertEqual(
            self.client.get('/api/v1/token/stats/syncs/yearly/', {'project_id': self.project_b.id}).status_code,
            status.HTTP_404_NOT_FOUND,
        )
        self.assertEqual(
            self.client.get('/api/v1/token/stats/errors/by-day/', {'computer_id': self.comp_b.id}).status_code,
            status.HTTP_404_NOT_FOUND,
        )
        attr_b = self.comp_b.get_cid_attribute()
        count_resp = self.client.get('/api/v1/token/stats/computers/attributes/count/', {'attributes': attr_b.id})
        self.assertEqual(count_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(count_resp.json(), 0)

        # Alerts hidden from scoped user; MGI stats superuser-only
        with patch('migasfree.stats.views.alerts.get_alerts', return_value=[{'msg': 'global'}]):
            alerts_resp = self.client.get('/api/v1/token/stats/alerts/')
            self.assertEqual(alerts_resp.status_code, status.HTTP_200_OK)
            self.assertEqual(alerts_resp.json(), [])

        self.assertEqual(
            self.client.get('/api/v1/token/stats/mgi/build-types/').status_code,
            status.HTTP_403_FORBIDDEN,
        )

    def test_safe_and_v4_tags_block_unauthorized_self_assignment(self):
        if not Attribute.objects.filter(pk=1).exists():
            prop_set = Property.objects.create(prefix='SET', sort='basic', name='Set', enabled=True)
            Attribute(id=1, property_att=prop_set, value='All Systems').save()

        prop_dmn, _ = Property.objects.get_or_create(prefix='DMN', defaults={'name': 'Domain', 'sort': 'server'})
        prop_srv = Property.objects.create(prefix='TAG', name='Tag', sort='server', enabled=True)
        Domain.objects.create(name='SECRET')
        secret_tag, _ = ServerAttribute.objects.get_or_create(property_att=prop_dmn, value='SECRET')
        allowed_tag = ServerAttribute.objects.create(property_att=prop_srv, value='allowed')
        self.deploy_a.included_attributes.add(allowed_tag)

        # v5 safe endpoint
        view = SafeComputerViewSet()
        view.project = self.project_a
        req = RequestFactory().post('/api/v1/safe/computers/tags/')
        req.data = {'msg': 'dummy', 'project': self.project_a.name}
        with (
            patch.object(view, 'get_claims', return_value={'id': self.comp_a.id, 'tags': ['DMN-SECRET']}),
            patch.object(view, 'create_response', side_effect=lambda d: {'msg': d}),
        ):
            resp_evil = view.tags(req)
        self.assertEqual(resp_evil.status_code, status.HTTP_403_FORBIDDEN)
        self.assertFalse(self.comp_a.tags.filter(id=secret_tag.id).exists())

        with (
            patch.object(view, 'get_claims', return_value={'id': self.comp_a.id, 'tags': ['TAG-allowed']}),
            patch.object(view, 'create_response', side_effect=lambda d: {'msg': d}),
        ):
            resp_ok = view.tags(req)
        self.assertEqual(resp_ok.status_code, status.HTTP_200_OK)
        self.assertTrue(self.comp_a.tags.filter(id=allowed_tag.id).exists())

        # v4 endpoint
        res_v4_evil = set_computer_tags(
            req,
            self.comp_a.name,
            self.comp_a.uuid,
            self.comp_a,
            {'set_computer_tags': {'tags': ['DMN-SECRET']}},
        )
        self.assertEqual(
            res_v4_evil['set_computer_tags.return']['errmfs']['code'],
            errmfs.USER_DOES_NOT_HAVE_PERMISSION,
        )

        res_v4_ok = set_computer_tags(
            req,
            self.comp_a.name,
            self.comp_a.uuid,
            self.comp_a,
            {'set_computer_tags': {'tags': ['TAG-allowed']}},
        )
        self.assertEqual(res_v4_ok['set_computer_tags.return']['errmfs']['code'], errmfs.ALL_OK)
