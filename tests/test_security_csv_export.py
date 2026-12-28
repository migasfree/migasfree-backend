import csv
import io
from unittest.mock import patch

from django.db import models
from django.urls import NoReverseMatch, reverse
from rest_framework import status
from rest_framework.test import APITestCase

from migasfree.app_catalog.models import Application
from migasfree.client.models import Computer
from migasfree.core.models import (
    BasicProperty,
    ClientAttribute,
    Platform,
    Project,
    UserProfile,
)


class TestCsvExportWithoutImportExport(APITestCase):
    def setUp(self):
        self.user = UserProfile.objects.create(
            username='exporter', email='exporter@test.com', password='secret', is_superuser=True
        )
        self.client.force_authenticate(user=self.user)
        self.platform = Platform.objects.create(name='Linux')
        self.project = Project.objects.create(
            name='=HYPERLINK("http://evil.test")',
            pms='apt',
            architecture='amd64',
            platform=self.platform,
            auto_register_computers=True,
        )
        BasicProperty.objects.get_or_create(prefix='CID', defaults={'name': 'COMPUTER ID'})
        self.computer = Computer.objects.create(name='pc-csv', uuid='uuid-csv-1', project=self.project)
        prop = BasicProperty.objects.create(prefix='TST', name='Test')
        self.attr = ClientAttribute.objects.create(property_att=prop, value='+SUM(A1:A2)', description='@formula')

    def _parse_csv(self, response):
        raw = b''.join(response.streaming_content) if response.streaming else response.content
        return list(csv.reader(io.StringIO(raw.decode('utf-8'))))

    def test_project_export_columns_and_formula_neutralization(self):
        resp = self.client.get('/api/v1/token/projects/export/')
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertTrue(resp.streaming)
        self.assertEqual(resp['Content-Type'], 'text/csv')
        self.assertEqual(resp['X-Content-Type-Options'], 'nosniff')
        rows = self._parse_csv(resp)
        self.assertEqual(rows[0], ['id', 'name', 'pms', 'auto_register_computers', 'platform__name'])
        self.assertEqual(rows[1][1], "'=HYPERLINK(\"http://evil.test\")")
        self.assertEqual(rows[1][3], '1')
        self.assertEqual(rows[1][4], 'Linux')

    def test_computer_export_uses_project_name_and_excludes_m2m(self):
        resp = self.client.get('/api/v1/token/computers/export/')
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        rows = self._parse_csv(resp)
        headers = rows[0]
        self.assertNotIn('software_history', headers)
        self.assertNotIn('sync_attributes', headers)
        proj_idx = headers.index('project')
        self.assertEqual(rows[1][proj_idx], "'=HYPERLINK(\"http://evil.test\")")

    def test_userprofile_export_excludes_password(self):
        resp = self.client.get('/api/v1/token/user-profiles/export/')
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        rows = self._parse_csv(resp)
        self.assertNotIn('password', rows[0])
        self.assertNotIn('user_ptr', rows[0])

    def test_clientattribute_export_includes_extra_fields_and_sanitizes(self):
        resp = self.client.get('/api/v1/token/features/export/')
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        rows = self._parse_csv(resp)
        self.assertEqual(
            rows[0], ['id', 'property_att', 'prefix', 'value', 'description', 'computers', 'latitude', 'longitude']
        )
        matched = [r for r in rows[1:] if r[2] == 'TST']
        self.assertEqual(len(matched), 1)
        self.assertEqual(matched[0][3], "'+SUM(A1:A2)")
        self.assertEqual(matched[0][4], "'@formula")

    def test_application_description_is_plain_textfield(self):
        field = Application._meta.get_field('description')
        self.assertIs(type(field), models.TextField)

    def test_removed_routes_return_404(self):
        with self.assertRaises(NoReverseMatch):
            reverse('django-admindocs-docroot')
        with self.assertRaises(NoReverseMatch):
            reverse('markdownx_markdownify')
        resp = self.client.get('/markdownx/markdownify/')
        self.assertEqual(resp.status_code, status.HTTP_404_NOT_FOUND)

    def test_messages_export_sanitizes_csv_formulas(self):
        fake_items = [
            {
                'created_at': '2026-12-28 10:00:00',
                'computer': {'id': 1, '__str__': 'pc-1', 'status': 'intended', 'summary': '=1+1'},
                'project': {'id': 1, 'name': '+proj'},
                'user': {'id': 1, 'name': '@user'},
                'message': '-alert',
            }
        ]
        with patch('migasfree.client.views.token.messages.MessageViewSet.get_queryset', return_value=fake_items):
            resp = self.client.get('/api/v1/token/messages/export/')
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        rows = self._parse_csv(resp)
        self.assertEqual(rows[1][4], "'=1+1")
        self.assertEqual(rows[1][6], "'+proj")
        self.assertEqual(rows[1][8], "'@user")
        self.assertEqual(rows[1][9], "'-alert")
