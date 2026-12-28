import asyncio
import json
import uuid
from unittest.mock import patch

from asgiref.testing import ApplicationCommunicator
from django.contrib import admin
from django.contrib.auth.models import Group, Permission
from django.core.cache import cache
from django.core.exceptions import PermissionDenied
from django.test import RequestFactory, TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from rest_framework import status
from rest_framework.authtoken.models import Token
from rest_framework.test import APITestCase
from rest_framework_simplejwt.tokens import AccessToken

from migasfree.app_catalog.models import Application, Category, PackagesByProject
from migasfree.client.models import Computer
from migasfree.core.admin import ServerAttributeAdmin, UserProfileAdmin
from migasfree.core.mixins import SafeConnectionMixin
from migasfree.core.models import (
    Domain,
    Platform,
    Project,
    Property,
    Scope,
    ServerAttribute,
    UserProfile,
)
from migasfree.core.serializers import ScopeWriteSerializer, UserProfileSerializer, UserProfileWriteSerializer
from migasfree.stats.consumers import AUTH_FAILED_CLOSE_CODE, AUTH_FORBIDDEN_CLOSE_CODE, StatsConsumer


class TestUserProfileSecurity(APITestCase):
    def setUp(self):
        self.admin = UserProfile.objects.create(
            username='p0_admin', email='admin@example.com', password='StrongPassword!99', is_superuser=True
        )
        self.other = UserProfile.objects.create(
            username='p0_other', email='other@example.com', password='StrongPassword!99', is_superuser=False
        )
        self.other_token, _ = Token.objects.get_or_create(user=self.other)

    def test_non_self_cannot_read_other_users_token(self):
        self.other.user_permissions.add(Permission.objects.get(codename='view_userprofile'))
        self.client.force_authenticate(user=self.other)
        response = self.client.get(reverse('userprofile-detail', kwargs={'pk': self.admin.pk}))
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)
        request = RequestFactory().get('/')
        request.user = self.other
        self.assertEqual(UserProfileSerializer(self.admin, context={'request': request}).data['token'], '')

    def test_user_can_read_own_token(self):
        self.other.user_permissions.add(Permission.objects.get(codename='view_userprofile'))
        self.client.force_authenticate(user=self.other)
        response = self.client.get(reverse('userprofile-detail', kwargs={'pk': self.other.pk}))
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.json()['token'], self.other_token.key)

    def test_user_without_view_userprofile_gets_403(self):
        self.client.force_authenticate(user=self.other)
        response = self.client.get(reverse('userprofile-detail', kwargs={'pk': self.admin.pk}))
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_non_superuser_cannot_rotate_other_users_token(self):
        self.other.user_permissions.add(Permission.objects.get(codename='add_userprofile'))
        self.client.force_authenticate(user=self.other)
        response = self.client.post(reverse('userprofile-set-token', kwargs={'pk': self.admin.pk}))
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_non_superuser_cannot_change_superuser_password(self):
        self.other.user_permissions.add(Permission.objects.get(codename='change_userprofile'))
        self.client.force_authenticate(user=self.other)
        response = self.client.put(
            reverse('userprofile-set-password', kwargs={'pk': self.admin.pk}),
            {'password': 'NewStrongPassword!42', 'password2': 'NewStrongPassword!42'},
        )
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_change_password_runs_django_validators(self):
        self.client.force_authenticate(user=self.admin)
        response = self.client.put(
            reverse('userprofile-set-password', kwargs={'pk': self.other.pk}),
            {'password': 'password', 'password2': 'password'},
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('password', response.json())

    def test_non_superuser_cannot_set_privileged_fields(self):
        self.other.user_permissions.add(Permission.objects.get(codename='change_userprofile'))
        self.client.force_authenticate(user=self.other)
        response = self.client.patch(
            reverse('userprofile-detail', kwargs={'pk': self.other.pk}),
            {'is_superuser': True},
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.other.refresh_from_db()
        self.assertFalse(self.other.is_superuser)

    def test_domain_admins_does_not_leak_tokens(self):
        group, _ = Group.objects.get_or_create(name='Domain Admin')
        self.admin.groups.add(group)
        Token.objects.get_or_create(user=self.admin)
        self.other.user_permissions.add(Permission.objects.get(codename='view_userprofile'))
        self.client.force_authenticate(user=self.other)
        response = self.client.get(reverse('userprofile-domain-admins'))
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

        self.client.force_authenticate(user=self.admin)
        resp_admin = self.client.get(reverse('userprofile-domain-admins'))
        self.assertEqual(resp_admin.status_code, status.HTTP_200_OK)
        admin_rows = [row for row in resp_admin.json() if row['id'] == self.admin.pk]
        self.assertEqual(len(admin_rows), 1)
        # Serializer still fails closed without request context
        self.assertEqual(UserProfileSerializer(self.admin).data['token'], '')

    def test_get_token_fails_closed_without_request_context(self):
        Token.objects.get_or_create(user=self.admin)
        self.assertEqual(UserProfileSerializer(self.admin).data['token'], '')

    def test_rest_auth_user_cannot_escalate_privileged_fields(self):
        original_username = self.other.username
        self.client.force_authenticate(user=self.other)
        response = self.client.patch(
            '/rest-auth/user/',
            {
                'username': 'renamed_admin',
                'is_superuser': True,
                'is_staff': True,
                'is_active': False,
                'first_name': 'Allowed',
            },
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.other.refresh_from_db()
        self.assertEqual(self.other.username, original_username)
        self.assertFalse(self.other.is_superuser)
        self.assertFalse(self.other.is_staff)
        self.assertTrue(self.other.is_active)
        self.assertEqual(self.other.first_name, 'Allowed')

    def test_write_serializer_fails_closed_without_request_context(self):
        serializer = UserProfileWriteSerializer(
            instance=self.other,
            data={'is_superuser': True},
            partial=True,
        )
        self.assertFalse(serializer.is_valid())
        self.assertIn('is_superuser', serializer.errors)

    def test_non_superuser_cannot_modify_is_active(self):
        self.other.user_permissions.add(Permission.objects.get(codename='change_userprofile'))
        self.client.force_authenticate(user=self.other)
        response = self.client.patch(
            reverse('userprofile-detail', kwargs={'pk': self.other.pk}),
            {'is_active': False},
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.other.refresh_from_db()
        self.assertTrue(self.other.is_active)

    def test_non_superuser_cannot_escape_domain_scope(self):
        d1 = Domain.objects.create(name='R2-D1')
        d2 = Domain.objects.create(name='R2-D2')
        self.other.domains.add(d1)
        self.other.domain_preference = d1
        self.other.save()
        self.other.user_permissions.add(Permission.objects.get(codename='change_userprofile'))
        self.client.force_authenticate(user=self.other)

        resp_clear = self.client.patch(
            reverse('userprofile-detail', kwargs={'pk': self.other.pk}),
            {'domain_preference': None, 'scope_preference': None},
            format='json',
        )
        self.assertEqual(resp_clear.status_code, status.HTTP_400_BAD_REQUEST)

        resp_other = self.client.patch(
            reverse('userprofile-detail', kwargs={'pk': self.other.pk}),
            {'domain_preference': d2.pk},
            format='json',
        )
        self.assertEqual(resp_other.status_code, status.HTTP_400_BAD_REQUEST)
        self.other.refresh_from_db()
        self.assertEqual(self.other.domain_preference_id, d1.pk)

    def test_scope_write_serializer_and_null_domain_scope_blocked(self):
        d1 = Domain.objects.create(name='R3-S1')
        d2 = Domain.objects.create(name='R3-S2')
        prop = Property.objects.create(prefix='R3T', name='R3 Tag', enabled=True, kind='N', sort='server')
        att_in = ServerAttribute.objects.create(property_att=prop, value='inside')
        att_out = ServerAttribute.objects.create(property_att=prop, value='outside')
        d1.included_attributes.add(att_in)
        d1.tags.add(att_in)
        d2.included_attributes.add(att_out)
        self.other.domains.add(d1)
        self.other.domain_preference = d1
        self.other.save()

        # Pre-existing null-domain scope cannot be selected by a domain-assigned user
        null_domain_scope = Scope.objects.create(name='R3 Null Scope', user=self.other, domain=None)
        self.other.user_permissions.add(Permission.objects.get(codename='change_userprofile'))
        self.client.force_authenticate(user=self.other)
        resp_null_scope = self.client.patch(
            reverse('userprofile-detail', kwargs={'pk': self.other.pk}),
            {'domain_preference': None, 'scope_preference': null_domain_scope.pk},
            format='json',
        )
        self.assertEqual(resp_null_scope.status_code, status.HTTP_400_BAD_REQUEST)

        req = RequestFactory().post('/api/v1/token/scopes/')
        req.user = self.other

        # Missing request context fails closed
        self.assertFalse(ScopeWriteSerializer(data={'name': 'no-ctx'}).is_valid())
        # Null domain rejected for domain-assigned user
        s_null_dom = ScopeWriteSerializer(data={'name': 'null-dom', 'domain': None}, context={'request': req})
        self.assertFalse(s_null_dom.is_valid())
        self.assertIn('domain', s_null_dom.errors)
        # Other user rejected
        s_other_user = ScopeWriteSerializer(
            data={'name': 'other-user', 'user': self.admin.pk, 'domain': d1.pk},
            context={'request': req},
        )
        self.assertFalse(s_other_user.is_valid())
        self.assertIn('user', s_other_user.errors)
        # Out-of-scope domain rejected
        s_other_dom = ScopeWriteSerializer(
            data={'name': 'other-dom', 'domain': d2.pk},
            context={'request': req},
        )
        self.assertFalse(s_other_dom.is_valid())
        self.assertIn('domain', s_other_dom.errors)
        # Out-of-scope attribute rejected
        s_out_att = ScopeWriteSerializer(
            data={'name': 'out-att', 'domain': d1.pk, 'included_attributes': [att_out.pk]},
            context={'request': req},
        )
        self.assertFalse(s_out_att.is_valid())
        self.assertIn('included_attributes', s_out_att.errors)
        # Valid scope inside user's domain succeeds and pins user to self
        s_ok = ScopeWriteSerializer(
            data={'name': 'valid-scope', 'domain': d1.pk, 'included_attributes': [att_in.pk]},
            context={'request': req},
        )
        self.assertTrue(s_ok.is_valid(), s_ok.errors)
        created = s_ok.save()
        self.assertEqual(created.user_id, self.other.pk)
        self.assertEqual(created.domain_id, d1.pk)

    def test_non_superuser_cannot_clear_sole_scope_preference_or_set_on_create(self):
        scoped_user = UserProfile.objects.create(
            username='r3_scoped_only', email='r3so@example.com', password='StrongPassword!99', is_superuser=False
        )
        dom = Domain.objects.create(name='R3-H02-Dom')
        scope = Scope.objects.create(name='R3-H02-Scope', user=scoped_user, domain=None)
        scoped_user.scope_preference = scope
        scoped_user.save()
        scoped_user.user_permissions.add(Permission.objects.get(codename='change_userprofile'))

        self.client.force_authenticate(user=scoped_user)
        resp_clear = self.client.patch(
            reverse('userprofile-detail', kwargs={'pk': scoped_user.pk}),
            {'scope_preference': None},
            format='json',
        )
        self.assertEqual(resp_clear.status_code, status.HTTP_400_BAD_REQUEST)
        scoped_user.refresh_from_db()
        self.assertEqual(scoped_user.scope_preference_id, scope.pk)

        req = RequestFactory().post('/api/v1/token/user-profiles/')
        req.user = scoped_user
        s_create_dom = UserProfileWriteSerializer(
            data={'username': 'r3_new_u', 'email': 'n@example.com', 'domain_preference': dom.pk},
            context={'request': req},
        )
        self.assertFalse(s_create_dom.is_valid())
        self.assertIn('domain_preference', s_create_dom.errors)

    def test_domain_viewset_scopes_reads_and_restricts_mutations_to_superuser(self):
        d1 = Domain.objects.create(name='R3-H03-D1')
        d2 = Domain.objects.create(name='R3-H03-D2')
        self.other.domains.add(d1)
        self.other.domain_preference = d1
        self.other.save()
        for codename in ('view_domain', 'add_domain', 'change_domain', 'delete_domain'):
            self.other.user_permissions.add(Permission.objects.get(codename=codename))

        self.client.force_authenticate(user=self.other)
        list_resp = self.client.get(reverse('domain-list'))
        self.assertEqual(list_resp.status_code, status.HTTP_200_OK)
        returned_ids = {item['id'] for item in list_resp.json()['results']}
        self.assertEqual(returned_ids, {d1.pk})

        self.assertEqual(
            self.client.get(reverse('domain-detail', kwargs={'pk': d2.pk})).status_code,
            status.HTTP_404_NOT_FOUND,
        )
        self.assertEqual(
            self.client.post(reverse('domain-list'), {'name': 'evil-dom', 'domain_admins': []}, format='json').status_code,
            status.HTTP_403_FORBIDDEN,
        )
        self.assertEqual(
            self.client.patch(
                reverse('domain-detail', kwargs={'pk': d1.pk}),
                {'domain_admins': [self.other.pk]},
                format='json',
            ).status_code,
            status.HTTP_403_FORBIDDEN,
        )
        self.assertEqual(
            self.client.delete(reverse('domain-detail', kwargs={'pk': d1.pk})).status_code,
            status.HTTP_403_FORBIDDEN,
        )

    def test_non_superuser_cannot_reset_other_non_superuser_password_and_superuser_rotates_token(self):
        victim = UserProfile.objects.create(
            username='r2_victim', email='victim@example.com', password='StrongPassword!99', is_superuser=False
        )
        old_token, _ = Token.objects.get_or_create(user=victim)
        self.other.user_permissions.add(Permission.objects.get(codename='change_userprofile'))
        self.client.force_authenticate(user=self.other)
        resp_forbidden = self.client.put(
            reverse('userprofile-set-password', kwargs={'pk': victim.pk}),
            {'password': 'NewStrongPassword!42', 'password2': 'NewStrongPassword!42'},
        )
        self.assertEqual(resp_forbidden.status_code, status.HTTP_403_FORBIDDEN)

        self.client.force_authenticate(user=self.admin)
        resp_ok = self.client.put(
            reverse('userprofile-set-password', kwargs={'pk': victim.pk}),
            {'password': 'NewStrongPassword!42', 'password2': 'NewStrongPassword!42'},
        )
        self.assertEqual(resp_ok.status_code, status.HTTP_200_OK)
        self.assertNotEqual(Token.objects.get(user=victim).key, old_token.key)

    def test_non_superuser_admin_form_disables_privileged_fields_for_other_users(self):
        self.other.is_staff = True
        self.other.save()
        self.other.user_permissions.add(Permission.objects.get(codename='change_userprofile'))
        model_admin = UserProfileAdmin(UserProfile, admin.site)
        request = RequestFactory().get('/')
        request.user = self.other
        form = model_admin.get_form(request, obj=self.admin, change=True)
        for field in ('username', 'is_active', 'is_staff', 'is_superuser', 'groups', 'user_permissions', 'domains'):
            self.assertTrue(form.base_fields[field].disabled, f'{field} should be disabled')

    def test_save_preserves_unusable_password_and_hashes_plaintext(self):
        self.other.set_unusable_password()
        self.other.save()
        self.other.refresh_from_db()
        self.assertFalse(self.other.has_usable_password())

        empty_user = UserProfile.objects.create(username='r2_empty_pw', email='empty@example.com', password='')
        self.assertFalse(empty_user.has_usable_password())

        plain_user = UserProfile.objects.create(
            username='r2_plain_pw', email='plain@example.com', password='StrongPassword!99'
        )
        self.assertTrue(plain_user.has_usable_password())
        self.assertTrue(plain_user.check_password('StrongPassword!99'))


class TestMessageViewSetPermissions(APITestCase):
    def setUp(self):
        self.admin = UserProfile.objects.create(
            username='msg_admin', email='admin@example.com', password='StrongPassword!99', is_superuser=True
        )
        self.regular = UserProfile.objects.create(
            username='msg_user', email='user@example.com', password='StrongPassword!99', is_superuser=False
        )

    def test_anonymous_is_unauthorized(self):
        self.assertEqual(self.client.get(reverse('messages-list')).status_code, status.HTTP_401_UNAUTHORIZED)
        self.assertEqual(self.client.get(reverse('messages-export')).status_code, status.HTTP_401_UNAUTHORIZED)
        self.assertEqual(
            self.client.delete(reverse('messages-detail', kwargs={'pk': 1})).status_code,
            status.HTTP_401_UNAUTHORIZED,
        )

    def test_non_superuser_is_forbidden(self):
        self.client.force_authenticate(user=self.regular)
        self.assertEqual(self.client.get(reverse('messages-list')).status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(self.client.get(reverse('messages-export')).status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(
            self.client.delete(reverse('messages-detail', kwargs={'pk': 1})).status_code,
            status.HTTP_403_FORBIDDEN,
        )


class TestAppCatalogPermissions(APITestCase):
    def setUp(self):
        self.play_user = UserProfile.objects.create(
            username='play_user', email='play@example.com', password='StrongPassword!99', is_staff=False
        )
        self.platform = Platform.objects.create(name='P0Linux')
        self.project = Project.objects.create(name='P0Proj', pms='apt', architecture='amd64', platform=self.platform)
        self.category = Category.objects.create(name='P0Cat')
        self.app = Application.objects.create(name='P0App', description='desc', category=self.category)
        PackagesByProject.objects.create(application=self.app, project=self.project, packages_to_install='pkg')
        self.computer = Computer.objects.create(name='P0PC', project=self.project, uuid=str(uuid.uuid4()))

    def test_anonymous_cannot_read_or_write_catalog(self):
        self.assertEqual(self.client.get(reverse('category-list')).status_code, status.HTTP_401_UNAUTHORIZED)
        self.assertEqual(self.client.get(reverse('application-list')).status_code, status.HTTP_401_UNAUTHORIZED)
        self.assertEqual(
            self.client.get(reverse('packagesbyproject-list')).status_code, status.HTTP_401_UNAUTHORIZED
        )
        self.assertEqual(
            self.client.post(reverse('category-list'), {'name': 'Evil'}).status_code, status.HTTP_401_UNAUTHORIZED
        )

    def test_authenticated_user_can_read_but_cannot_mutate_catalog(self):
        self.client.force_authenticate(user=self.play_user)
        self.assertEqual(self.client.get(reverse('category-list')).status_code, status.HTTP_200_OK)
        self.assertEqual(
            self.client.get(reverse('application-available'), {'cid': self.computer.pk}).status_code,
            status.HTTP_200_OK,
        )
        self.assertEqual(
            self.client.post(reverse('category-list'), {'name': 'Evil'}).status_code, status.HTTP_403_FORBIDDEN
        )
        self.assertEqual(
            self.client.delete(reverse('category-detail', kwargs={'pk': self.category.pk})).status_code,
            status.HTTP_403_FORBIDDEN,
        )


class TestCheckScopeAndAdminXSS(TestCase):
    def setUp(self):
        self.platform = Platform.objects.create(name='XSSLinux')
        self.project = Project.objects.create(name='XSSProj', pms='apt', architecture='amd64', platform=self.platform)
        self.prop = Property.objects.create(name='TagProp', prefix='TGP', sort='server')
        self.tag = ServerAttribute.objects.create(property_att=self.prop, value='t1')
        self.computer = Computer.objects.create(
            name='<script>alert(1)</script>{foo}',
            project=self.project,
            uuid=str(uuid.uuid4()),
        )
        self.computer.sync_attributes.add(self.tag)

    def test_inflicted_computers_escapes_html_and_braces(self):
        model_admin = ServerAttributeAdmin(ServerAttribute, admin.site)
        rendered = model_admin.inflicted_computers(self.tag)
        self.assertNotIn('<script>', rendered)
        self.assertIn('&lt;script&gt;', rendered)
        self.assertIn('{foo}', rendered)

    def test_check_scope_fail_closed_for_empty_scoped_user(self):
        domain = Domain.objects.create(name='EMPTY-DMN')
        user = UserProfile.objects.create(
            username='scoped_empty', email='scoped@example.com', password='StrongPassword!99'
        )
        scope = Scope.objects.create(name='empty-scope', domain=domain, user=user)
        user.domain_preference = domain
        user.scope_preference = scope
        user.save()

        with self.assertRaises(PermissionDenied):
            user.check_scope(self.computer.pk)

    def test_check_scope_allows_view_all(self):
        user = UserProfile.objects.create(username='global_user', email='g@example.com', password='StrongPassword!99')
        # Should not raise
        user.check_scope(self.computer.pk)


class TestProjectKeysAutocreate(TestCase):
    def setUp(self):
        cache.clear()
        self.platform = Platform.objects.create(name='PKLinux')
        self.project = Project.objects.create(name='pkproj', pms='apt', architecture='amd64', platform=self.platform)
        self.creator = UserProfile.objects.create(
            username='pk_creator', email='pk@example.com', password='StrongPassword!99', is_superuser=False
        )
        self.creator.user_permissions.add(
            Permission.objects.get(codename='add_project'),
            Permission.objects.get(codename='add_platform'),
            Permission.objects.get(codename='add_computer'),
        )
        self.url = '/api/v1/public/keys/project/'

    @override_settings(MIGASFREE_AUTOREGISTER=True, MIGASFREE_ALLOW_PROJECT_AUTOCREATE=False)
    def test_anonymous_cannot_autocreate_new_project(self):
        response = self.client.post(
            self.url,
            {
                'username': '',
                'password': '',
                'project': 'brand-new-evil-proj',
                'pms': 'apt',
                'platform': 'Linux',
                'architecture': 'amd64',
            },
        )
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertFalse(Project.objects.filter(name='brand-new-evil-proj').exists())

    @override_settings(MIGASFREE_AUTOREGISTER=True, MIGASFREE_ALLOW_PROJECT_AUTOCREATE=False)
    def test_anonymous_can_still_register_on_existing_project(self):
        response = self.client.post(
            self.url,
            {
                'username': '',
                'password': '',
                'project': 'pkproj',
                'pms': 'apt',
                'platform': 'Linux',
                'architecture': 'amd64',
            },
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)

    @override_settings(
        MIGASFREE_AUTOREGISTER=True,
        MIGASFREE_ALLOW_PROJECT_AUTOCREATE=False,
        MIGASFREE_AUTOREGISTER_ALLOWED_NETWORKS=['10.0.0.0/8'],
    )
    def test_anonymous_blocked_when_ip_outside_allowed_networks(self):
        response = self.client.post(
            self.url,
            {
                'username': '',
                'password': '',
                'project': 'pkproj',
                'pms': 'apt',
                'platform': 'Linux',
                'architecture': 'amd64',
            },
            REMOTE_ADDR='203.0.113.10',
        )
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    @override_settings(MIGASFREE_AUTOREGISTER=False, MIGASFREE_ALLOW_PROJECT_AUTOCREATE=False)
    def test_non_superuser_with_add_perms_can_create_project(self):
        response = self.client.post(
            self.url,
            {
                'username': 'pk_creator',
                'password': 'StrongPassword!99',
                'project': 'authorized-new-proj',
                'pms': 'apt',
                'platform': 'PKLinux',
                'architecture': 'amd64',
            },
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertTrue(Project.objects.filter(name='authorized-new-proj').exists())


class TestGraphQLAuth(TestCase):
    def setUp(self):
        self.user = UserProfile.objects.create(
            username='gql_admin', email='gql@example.com', password='StrongPassword!99', is_superuser=True
        )
        self.token, _ = Token.objects.get_or_create(user=self.user)
        self.jwt = str(AccessToken.for_user(self.user))

    def _post(self, query, **headers):
        return self.client.post(
            '/graphql',
            data=json.dumps({'query': query}),
            content_type='application/json',
            **headers,
        )

    def test_unauthenticated_returns_401(self):
        response = self._post('{ allPlatforms { id } }')
        self.assertEqual(response.status_code, 401)

    def test_invalid_token_returns_401(self):
        response = self._post('{ allPlatforms { id } }', HTTP_AUTHORIZATION='Token invalid')
        self.assertEqual(response.status_code, 401)

    def test_drf_token_authenticates(self):
        response = self._post('{ allPlatforms { id } }', HTTP_AUTHORIZATION=f'Token {self.token.key}')
        self.assertEqual(response.status_code, 200)
        self.assertNotIn('errors', response.json())

    def test_jwt_authenticates(self):
        response = self._post('{ allPlatforms { id } }', HTTP_AUTHORIZATION=f'Bearer {self.jwt}')
        self.assertEqual(response.status_code, 200)
        self.assertNotIn('errors', response.json())

    @override_settings(DEBUG=False)
    def test_introspection_disabled_when_not_debug(self):
        response = self._post('{ __schema { types { name } } }', HTTP_AUTHORIZATION=f'Token {self.token.key}')
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('errors', response.json())

    def test_cyclic_fragments_do_not_crash(self):
        query = (
            'query { ...A } '
            'fragment A on Query { ...B allPlatforms { id } } '
            'fragment B on Query { ...A }'
        )
        response = self._post(query, HTTP_AUTHORIZATION=f'Token {self.token.key}')
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('errors', response.json())

    def test_field_count_limit_blocks_alias_amplification(self):
        aliases = ' '.join(f'p{i}: allPlatforms {{ id }}' for i in range(60))
        response = self._post(f'{{ {aliases} }}', HTTP_AUTHORIZATION=f'Token {self.token.key}')
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('maximum allowed limit', str(response.json()['errors']))

    def test_field_count_limit_blocks_typename_alias_spam(self):
        aliases = ' '.join(f't{i}: __typename' for i in range(110))
        response = self._post(f'{{ {aliases} }}', HTTP_AUTHORIZATION=f'Token {self.token.key}')
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('maximum allowed limit', str(response.json()['errors']))

    def test_fragment_bomb_with_typename_blocked_linearly(self):
        frags = [f'fragment F{i} on Query {{ ...F{i + 1} ...F{i + 1} }}' for i in range(25)]
        frags.append('fragment F25 on Query { __typename }')
        query = f'query {{ ...F0 }} {" ".join(frags)}'
        response = self._post(query, HTTP_AUTHORIZATION=f'Token {self.token.key}')
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('maximum allowed limit', str(response.json()['errors']))

    def test_graphql_rate_limit_returns_429(self):
        with (
            patch('migasfree.schema.UserRateThrottle.allow_request', return_value=False),
            patch('migasfree.schema.UserRateThrottle.wait', return_value=42.0),
        ):
            response = self._post('{ allPlatforms { id } }', HTTP_AUTHORIZATION=f'Token {self.token.key}')
        self.assertEqual(response.status_code, status.HTTP_429_TOO_MANY_REQUESTS)
        self.assertEqual(response['Retry-After'], '42')

    def test_user_without_view_permission_denied(self):
        limited = UserProfile.objects.create(
            username='gql_limited', email='gqll@example.com', password='StrongPassword!99', is_superuser=False
        )
        limited_token, _ = Token.objects.get_or_create(user=limited)
        response = self._post('{ allPlatforms { id } }', HTTP_AUTHORIZATION=f'Token {limited_token.key}')
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertIn('Permission denied', str(response.json().get('errors', '')))

    def test_no_reverse_relation_traversal_and_nested_computer_perms(self):
        # Reverse relations must not be exposed on scoped/reference types
        for query in (
            '{ allSchedules { deploymentSet { id } } }',
            '{ allPlatforms { projectSet { id } } }',
            '{ allProjects { computerSet { id } } }',
            '{ allComputers { attributes { computerSet { id } } } }',
        ):
            resp = self._post(query, HTTP_AUTHORIZATION=f'Token {self.token.key}')
            self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST, msg=query)

        # Nested ComputerType resolvers require their own view_* permissions
        limited = UserProfile.objects.create(
            username='gql_comp_only', email='gqlco@example.com', password='StrongPassword!99', is_superuser=False
        )
        limited.user_permissions.add(Permission.objects.get(content_type__app_label='client', codename='view_computer'))
        limited_token, _ = Token.objects.get_or_create(user=limited)
        platform = Platform.objects.create(name='GQL-Lin')
        project = Project.objects.create(name='gql-proj', pms='apt', architecture='amd64', platform=platform)
        comp = Computer.objects.create(name='gql-pc', uuid=str(uuid.uuid4()), project=project)

        for field in ('errors { id }', 'faults { id }', 'softwareHistory { id }', 'hardware { id }', 'devices { id }'):
            resp = self._post(
                f'{{ computer(id: "{comp.id}") {{ id {field} }} }}',
                HTTP_AUTHORIZATION=f'Token {limited_token.key}',
            )
            self.assertEqual(resp.status_code, status.HTTP_200_OK, msg=field)
            self.assertIn('Permission denied', str(resp.json().get('errors', '')), msg=field)


class _WebsocketCommunicator(ApplicationCommunicator):
    def __init__(self, application, path):
        super().__init__(
            application,
            {'type': 'websocket', 'path': path, 'query_string': b'', 'headers': [], 'subprotocols': []},
        )

    async def connect(self, timeout=1):
        await self.send_input({'type': 'websocket.connect'})
        response = await self.receive_output(timeout)
        if response['type'] == 'websocket.close':
            return (False, response.get('code', 1000))
        return (True, response.get('subprotocol'))

    async def send_json_to(self, data):
        await self.send_input({'type': 'websocket.receive', 'text': json.dumps(data)})

    async def receive_json_from(self, timeout=1):
        response = await self.receive_output(timeout)
        return json.loads(response['text'])

    async def disconnect(self, code=1000):
        await self.send_input({'type': 'websocket.disconnect', 'code': code})
        await self.wait()


class TestStatsConsumerAuth(TransactionTestCase):
    def setUp(self):
        self.user = UserProfile.objects.create(
            username='ws_user', email='ws@example.com', password='StrongPassword!99', is_active=True, is_staff=True
        )
        self.token, _ = Token.objects.get_or_create(user=self.user)
        self.jwt = str(AccessToken.for_user(self.user))

    def test_invalid_first_message_closes_4401(self):
        async def run():
            communicator = _WebsocketCommunicator(StatsConsumer.as_asgi(), '/alerts/')
            connected, _ = await communicator.connect()
            self.assertTrue(connected)
            await communicator.send_json_to({'type': 'ping'})
            msg = await communicator.receive_json_from()
            self.assertEqual(msg['type'], 'auth_error')
            out = await communicator.receive_output()
            self.assertEqual(out['type'], 'websocket.close')
            self.assertEqual(out['code'], AUTH_FAILED_CLOSE_CODE)

        with patch('migasfree.stats.consumers.StatsConsumer.channel_layer', create=True):
            asyncio.run(run())

    def test_valid_drf_token_authenticates_and_receives_alerts(self):
        async def run():
            communicator = _WebsocketCommunicator(StatsConsumer.as_asgi(), '/alerts/')
            connected, _ = await communicator.connect()
            self.assertTrue(connected)
            await communicator.send_json_to({'type': 'auth', 'token': self.token.key})
            msg = await communicator.receive_json_from()
            self.assertEqual(msg, {'type': 'auth_ok'})
            await communicator.disconnect()

        asyncio.run(run())

    def test_valid_jwt_authenticates(self):
        async def run():
            communicator = _WebsocketCommunicator(StatsConsumer.as_asgi(), '/alerts/')
            connected, _ = await communicator.connect()
            self.assertTrue(connected)
            await communicator.send_json_to({'type': 'auth', 'token': self.jwt})
            msg = await communicator.receive_json_from()
            self.assertEqual(msg, {'type': 'auth_ok'})
            await communicator.disconnect()

        asyncio.run(run())

    def test_non_staff_user_closed_4403(self):
        non_staff = UserProfile.objects.create(
            username='ws_play', email='wsp@example.com', password='StrongPassword!99', is_active=True, is_staff=False
        )
        non_staff_token, _ = Token.objects.get_or_create(user=non_staff)

        async def run():
            communicator = _WebsocketCommunicator(StatsConsumer.as_asgi(), '/alerts/')
            connected, _ = await communicator.connect()
            self.assertTrue(connected)
            await communicator.send_json_to({'type': 'auth', 'token': non_staff_token.key})
            msg = await communicator.receive_json_from()
            self.assertEqual(msg['type'], 'auth_error')
            out = await communicator.receive_output()
            self.assertEqual(out['type'], 'websocket.close')
            self.assertEqual(out['code'], AUTH_FORBIDDEN_CLOSE_CODE)

        asyncio.run(run())


class TestSafeConnectionLogRedaction(TestCase):
    def test_get_claims_and_create_response_redact_sensitive_keys(self):
        mixin = SafeConnectionMixin()
        mixin.verify_key = 'dummy.pub'
        mixin.encrypt_key = 'dummy.pub'
        sensitive_payload = {
            'username': 'admin',
            'password': 'SuperSecretPassword!99',
            'nested': {'api_token': 'tok-123', 'key': 'priv-key-bytes', 'keyboard': 'es'},
        }

        with (
            patch('migasfree.core.mixins.secure.unwrap', return_value=sensitive_payload),
            patch('migasfree.core.mixins.secure.wrap', return_value='wrapped'),
            self.assertLogs('migasfree', level='DEBUG') as logs,
        ):
            claims = mixin.get_claims({'msg': 'abc', 'project': 'linux'})
            mixin.create_response(sensitive_payload)

        # Original return value must remain intact for callers
        self.assertEqual(claims['password'], 'SuperSecretPassword!99')
        joined = '\n'.join(logs.output)
        self.assertNotIn('SuperSecretPassword!99', joined)
        self.assertNotIn('tok-123', joined)
        self.assertNotIn('priv-key-bytes', joined)
        self.assertIn('***REDACTED***', joined)
        self.assertIn("'keyboard': 'es'", joined)
