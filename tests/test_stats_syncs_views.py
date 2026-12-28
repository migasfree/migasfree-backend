import redis
from django.conf import settings
from django.urls import reverse
from rest_framework import status
from rest_framework.exceptions import ValidationError as DRFValidationError
from rest_framework.test import APIClient, APITestCase

from migasfree.core.models import Platform, Project, UserProfile
from migasfree.stats.views.events import month_interval


class TestYearlySync(APITestCase):
    def setUp(self):
        self.user = UserProfile.objects.create(
            username='test', email='test@test.com', password='test', is_superuser=True
        )
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)

        self.platform = Platform.objects.create(name='Linux')
        self.project = Project.objects.create(name='Vitalinux', platform=self.platform, pms='apt', architecture='amd64')

        self.con = redis.Redis(host=settings.REDIS_HOST, port=settings.REDIS_PORT, db=settings.REDIS_DB + 1)
        self.con.flushdb()

    def tearDown(self):
        self.con.flushdb()

    def test_yearly_sync_ok(self):
        self.con.set(f'migasfree:stats:{self.project.pk}:years:2022', 1)
        self.con.set('migasfree:stats:years:2022', 1)

        url = reverse('stats-syncs-yearly')
        params = {'begin': 2022, 'end': 2023, 'project_id': self.project.pk}
        response = self.client.get(url, data=params)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(len(response.data), 1)

    def test_yearly_sync_no_project_id(self):
        self.con.set('migasfree:stats:years:2022', 1)

        url = reverse('stats-syncs-yearly')
        params = {'begin': 2022, 'end': 2023}
        response = self.client.get(url, data=params)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(len(response.data), 1)

    def test_yearly_sync_invalid_project_id(self):
        self.con.set('migasfree:stats:years:2022', 1)

        url = reverse('stats-syncs-yearly')
        params = {'begin': 2022, 'end': 2023, 'project_id': 9999}
        response = self.client.get(url, data=params)

        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_yearly_sync_invalid_begin_end(self):
        self.con.set('migasfree:stats:years:2022', 1)

        url = reverse('stats-syncs-yearly')
        params = {'begin': 0, 'end': 2023}
        response = self.client.get(url, data=params)
        print(response.data)

        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)


class TestMonthlySync(APITestCase):
    def setUp(self):
        self.user = UserProfile.objects.create(
            username='test', email='test@test.com', password='test', is_superuser=True
        )
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)

        self.platform = Platform.objects.create(name='Linux')
        self.project = Project.objects.create(name='Vitalinux', platform=self.platform, pms='apt', architecture='amd64')

        self.con = redis.Redis(host=settings.REDIS_HOST, port=settings.REDIS_PORT, db=settings.REDIS_DB + 1)
        self.con.flushdb()

    def tearDown(self):
        self.con.flushdb()

    def test_monthly_sync_ok(self):
        self.con.set(f'migasfree:stats:{self.project.pk}:months:202201', 1)
        self.con.set('migasfree:stats:months:202201', 1)

        url = reverse('stats-syncs-monthly')
        params = {'begin': '2022-01', 'end': '2022-02', 'project_id': self.project.pk}
        response = self.client.get(url, data=params)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.json()['x_labels'], ['2022-01'])

    def test_yearly_sync_rejects_non_integer_and_excessive_range(self):
        url = reverse('stats-syncs-yearly')
        self.assertEqual(
            self.client.get(url, data={'begin': 'abc', 'end': 2023}).status_code,
            status.HTTP_400_BAD_REQUEST,
        )
        self.assertEqual(
            self.client.get(url, data={'begin': 2000, 'end': 2050}).status_code,
            status.HTTP_400_BAD_REQUEST,
        )

    def test_monthly_daily_hourly_reject_excessive_ranges(self):
        self.assertEqual(
            self.client.get(reverse('stats-syncs-monthly'), data={'begin': '2000-01', 'end': '2030-01'}).status_code,
            status.HTTP_400_BAD_REQUEST,
        )
        self.assertEqual(
            self.client.get(
                reverse('stats-syncs-daily'), data={'begin': '2020-01-01', 'end': '2025-01-01'}
            ).status_code,
            status.HTTP_400_BAD_REQUEST,
        )
        self.assertEqual(
            self.client.get(
                reverse('stats-syncs-hourly'), data={'begin': '2025-01-01T00', 'end': '2025-06-01T00'}
            ).status_code,
            status.HTTP_400_BAD_REQUEST,
        )
        with self.assertRaises(DRFValidationError):
            month_interval('2000-01', '2030-01')
