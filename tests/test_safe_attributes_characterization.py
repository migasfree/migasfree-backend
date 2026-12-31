from unittest.mock import patch

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from rest_framework import status
from rest_framework.test import APIRequestFactory

from migasfree.client.models import Computer
from migasfree.client.views.safe.computer import SafeComputerViewSet
from migasfree.core.models import (
    Attribute,
    AttributeSet,
    BasicAttribute,
    Domain,
    Platform,
    Project,
    Property,
    ServerAttribute,
)


def _real_queries(ctx):
    """Exclude EXPLAIN queries injected by django-silk in development settings."""
    return [q for q in ctx if not q['sql'].lstrip().upper().startswith('EXPLAIN ')]


def create_base_properties():
    set_prop = Property.objects.create(prefix='SET', name='Attribute Set', enabled=True, kind='N', sort='basic')
    all_systems = Attribute.objects.create(set_prop, 'All Systems')
    Property.objects.create(prefix='CID', name='Computer ID', enabled=True, kind='N', sort='basic')
    Property.objects.create(prefix='PLT', name='Platform', enabled=True, kind='N', sort='basic')
    Property.objects.create(prefix='IP', name='IP Address', enabled=True, kind='N', sort='basic')
    Property.objects.create(prefix='PRJ', name='Project', enabled=True, kind='N', sort='basic')
    Property.objects.create(prefix='USR', name='User', enabled=True, kind='N', sort='basic')
    return set_prop, all_systems


class TestDomainProcessCharacterization(TestCase):
    def setUp(self):
        self.net_prop = Property.objects.create(prefix='NET', name='Network', enabled=True, kind='N', sort='client')
        self.os_prop = Property.objects.create(prefix='OS', name='OS', enabled=True, kind='N', sort='client')
        self.net_office = Attribute.objects.create(self.net_prop, '10.0.0.0/24')
        self.net_lab = Attribute.objects.create(self.net_prop, '10.0.1.0/24')
        self.os_old = Attribute.objects.create(self.os_prop, 'legacy')

        self.dom_office = Domain.objects.create(name='office')
        self.dom_office.included_attributes.add(self.net_office)
        self.dom_office.excluded_attributes.add(self.os_old)

        self.dom_lab = Domain.objects.create(name='lab')
        self.dom_lab.included_attributes.add(self.net_lab)

        self.dom_empty = Domain.objects.create(name='empty')

    def test_empty_attributes_matches_no_domain(self):
        self.assertEqual(Domain.process([]), [])

    def test_included_attribute_matches_domain(self):
        result = Domain.process([self.net_office.id])
        values = list(Attribute.objects.filter(id__in=result).values_list('property_att__prefix', 'value'))
        self.assertEqual(values, [('DMN', 'OFFICE')])

    def test_excluded_attribute_overrides_included(self):
        result = Domain.process([self.net_office.id, self.os_old.id])
        self.assertEqual(result, [])

    def test_multiple_domains_and_empty_domain(self):
        result = Domain.process([self.net_office.id, self.net_lab.id])
        values = set(Attribute.objects.filter(id__in=result).values_list('property_att__prefix', 'value'))
        self.assertEqual(values, {('DMN', 'OFFICE'), ('DMN', 'LAB')})

    def test_process_is_idempotent(self):
        first = Domain.process([self.net_office.id])
        second = Domain.process([self.net_office.id])
        self.assertEqual(first, second)
        self.assertEqual(Attribute.objects.filter(property_att__prefix='DMN', value='OFFICE').count(), 1)


class TestAttributeSetProcessCharacterization(TestCase):
    def setUp(self):
        self.set_prop, self.all_systems = create_base_properties()
        self.net_prop = Property.objects.create(prefix='NET', name='Network', enabled=True, kind='N', sort='client')
        self.os_prop = Property.objects.create(prefix='OS', name='OS', enabled=True, kind='N', sort='client')

        self.net_a = Attribute.objects.create(self.net_prop, '10.1.0.0/24')
        self.net_b = Attribute.objects.create(self.net_prop, '10.2.0.0/24')
        self.os_old = Attribute.objects.create(self.os_prop, 'legacy')

        # Chain: Set1 <- Set2 <- Set3 <- net_a
        self.set3 = AttributeSet.objects.create(name='Set3', enabled=True)
        self.set3.included_attributes.add(self.net_a)
        self.set3_attr = Attribute.objects.get(property_att=self.set_prop, value='Set3')

        self.set2 = AttributeSet.objects.create(name='Set2', enabled=True)
        self.set2.included_attributes.add(self.set3_attr)
        self.set2_attr = Attribute.objects.get(property_att=self.set_prop, value='Set2')

        self.set1 = AttributeSet.objects.create(name='Set1', enabled=True)
        self.set1.included_attributes.add(self.set2_attr)
        self.set1.excluded_attributes.add(self.os_old)

        self.set_disabled = AttributeSet.objects.create(name='DisabledSet', enabled=False)
        self.set_disabled.included_attributes.add(self.net_a)

        self.set_all = AttributeSet.objects.create(name='GlobalSet', enabled=True)
        self.set_all.included_attributes.add(self.all_systems)

        self.set_empty = AttributeSet.objects.create(name='EmptySet', enabled=True)

    def test_empty_attributes_matches_no_set(self):
        self.assertEqual(AttributeSet.process([]), [])

    def test_chained_dependencies_match_transitively(self):
        attrs = [self.net_a.id]
        result = AttributeSet.process(attrs)
        values = set(Attribute.objects.filter(id__in=result).values_list('value', flat=True))
        self.assertEqual(values, {'Set3', 'Set2', 'Set1'})

    def test_exclusion_applies_to_dependent_set(self):
        attrs = [self.net_a.id, self.os_old.id]
        result = AttributeSet.process(attrs)
        values = set(Attribute.objects.filter(id__in=result).values_list('value', flat=True))
        self.assertEqual(values, {'Set3', 'Set2'})

    def test_disabled_set_is_ignored(self):
        attrs = [self.net_a.id]
        result = AttributeSet.process(attrs)
        values = set(Attribute.objects.filter(id__in=result).values_list('value', flat=True))
        self.assertNotIn('DisabledSet', values)

    def test_all_systems_matches_global_set(self):
        attrs = [self.all_systems.id]
        result = AttributeSet.process(attrs)
        values = set(Attribute.objects.filter(id__in=result).values_list('value', flat=True))
        self.assertEqual(values, {'GlobalSet'})

    def test_process_is_idempotent(self):
        first = set(AttributeSet.process([self.net_a.id, self.all_systems.id]))
        second = set(AttributeSet.process([self.net_a.id, self.all_systems.id]))
        self.assertEqual(first, second)

    def test_process_appends_matched_set_ids_to_input_list(self):
        attrs = [self.net_a.id]
        result = AttributeSet.process(attrs)
        self.assertTrue(result)
        for set_attr_id in result:
            self.assertIn(set_attr_id, attrs)

    def test_cache_invalidation_on_create_include_exclude_remove_disable_rename_delete(self):
        # Warm cache
        initial = set(
            Attribute.objects.filter(id__in=AttributeSet.process([self.net_b.id])).values_list('value', flat=True)
        )
        self.assertEqual(initial, set())

        # Create + include
        dyn = AttributeSet.objects.create(name='DynSet', enabled=True)
        dyn.included_attributes.add(self.net_b)
        matched = set(
            Attribute.objects.filter(id__in=AttributeSet.process([self.net_b.id])).values_list('value', flat=True)
        )
        self.assertEqual(matched, {'DynSet'})

        # Exclude overrides include
        dyn.excluded_attributes.add(self.os_old)
        matched = set(
            Attribute.objects.filter(id__in=AttributeSet.process([self.net_b.id, self.os_old.id])).values_list(
                'value', flat=True
            )
        )
        self.assertEqual(matched, set())

        # Rename
        dyn.name = 'DynSetRenamed'
        dyn.save()
        matched = set(
            Attribute.objects.filter(id__in=AttributeSet.process([self.net_b.id])).values_list('value', flat=True)
        )
        self.assertEqual(matched, {'DynSetRenamed'})

        # Disable
        dyn.enabled = False
        dyn.save()
        matched = set(
            Attribute.objects.filter(id__in=AttributeSet.process([self.net_b.id])).values_list('value', flat=True)
        )
        self.assertEqual(matched, set())

        # Re-enable, then remove included attribute
        dyn.enabled = True
        dyn.save()
        self.assertEqual(
            set(Attribute.objects.filter(id__in=AttributeSet.process([self.net_b.id])).values_list('value', flat=True)),
            {'DynSetRenamed'},
        )
        dyn.included_attributes.remove(self.net_b)
        self.assertEqual(AttributeSet.process([self.net_b.id]), [])

        # Re-add, then clear included attributes
        dyn.included_attributes.add(self.net_b)
        self.assertEqual(len(AttributeSet.process([self.net_b.id])), 1)
        dyn.included_attributes.clear()
        self.assertEqual(AttributeSet.process([self.net_b.id]), [])

        # Re-add, then delete set
        dyn.included_attributes.add(self.net_b)
        self.assertEqual(len(AttributeSet.process([self.net_b.id])), 1)
        dyn.delete()
        self.assertEqual(AttributeSet.process([self.net_b.id]), [])

    def test_attribute_set_process_query_count(self):
        # First call builds the plan from DB (deduplicated: <= 5 queries)
        with CaptureQueriesContext(connection) as cold_ctx:
            first = AttributeSet.process([self.net_a.id])
        self.assertEqual(len(first), 3)
        cold_queries = _real_queries(cold_ctx)
        self.assertLessEqual(
            len(cold_queries),
            5,
            f'Expected <= 5 SQL queries on cold AttributeSet.process(), got {len(cold_queries)}',
        )

        # Second call reuses the cached plan (0 SQL queries)
        with CaptureQueriesContext(connection) as warm_ctx:
            second = AttributeSet.process([self.net_a.id])
        self.assertEqual(first, second)
        warm_queries = _real_queries(warm_ctx)
        self.assertEqual(
            len(warm_queries),
            0,
            f'Expected 0 SQL queries on warm AttributeSet.process(), got {len(warm_queries)}',
        )


class TestBasicAttributeProcessCharacterization(TestCase):
    def setUp(self):
        self.set_prop, self.all_systems = create_base_properties()

    def test_creates_all_basic_attributes_and_is_idempotent(self):
        kwargs = {
            'id': 42,
            'description': 'pc-42',
            'platform': 'Linux',
            'ip_address': '10.0.0.42',
            'project': 'Acme',
            'user': 'alice',
        }
        first_ids = BasicAttribute.process(**kwargs)
        pairs = set(Attribute.objects.filter(id__in=first_ids).values_list('property_att__prefix', 'value'))
        self.assertEqual(
            pairs,
            {
                ('SET', 'All Systems'),
                ('CID', '42'),
                ('PLT', 'Linux'),
                ('IP', '10.0.0.42'),
                ('PRJ', 'Acme'),
                ('USR', 'alice'),
            },
        )
        cid_attr = Attribute.objects.get(property_att__prefix='CID', value='42')
        self.assertEqual(cid_attr.description, 'pc-42')

        # Updating description should persist on the existing CID attribute
        kwargs['description'] = 'pc-42-updated'
        second_ids = BasicAttribute.process(**kwargs)
        self.assertEqual(set(first_ids), set(second_ids))
        cid_attr.refresh_from_db()
        self.assertEqual(cid_attr.description, 'pc-42-updated')

    def test_respects_disabled_basic_property(self):
        Property.objects.filter(prefix='USR').update(enabled=False)
        ids = BasicAttribute.process(
            id=7,
            description='pc-7',
            platform='Linux',
            ip_address='10.0.0.7',
            project='Acme',
            user='bob',
        )
        prefixes = set(Attribute.objects.filter(id__in=ids).values_list('property_att__prefix', flat=True))
        self.assertNotIn('USR', prefixes)
        self.assertIn('CID', prefixes)

    def test_basic_attribute_process_query_count(self):
        kwargs = {
            'id': 99,
            'description': 'pc-99',
            'platform': 'Linux',
            'ip_address': '10.0.0.99',
            'project': 'Acme',
            'user': 'carol',
        }
        # Warm rows so get_or_create hits the fast SELECT path
        BasicAttribute.process(**kwargs)

        with CaptureQueriesContext(connection) as ctx:
            ids = BasicAttribute.process(**kwargs)
        self.assertEqual(len(ids), 6)
        real_queries = _real_queries(ctx)
        self.assertLessEqual(
            len(real_queries),
            7,
            f'Expected <= 7 SQL queries in BasicAttribute.process(), got {len(real_queries)}',
        )


class TestSafeAttributesEndpointCharacterization(TestCase):
    def setUp(self):
        self.factory = APIRequestFactory()
        self.set_prop, self.all_systems = create_base_properties()

        self.net_prop = Property.objects.create(prefix='NET', name='Network', enabled=True, kind='N', sort='client')
        self.lst_prop = Property.objects.create(prefix='LST', name='List', enabled=True, kind='-', sort='client')
        self.cdn_prop = Property.objects.create(prefix='CDN', name='Codename', enabled=True, kind='L', sort='client')
        self.srv_enabled_prop = Property.objects.create(prefix='TAG', name='Tag', enabled=True, kind='N', sort='server')
        self.srv_disabled_prop = Property.objects.create(
            prefix='OLD', name='Disabled Tag', enabled=False, kind='N', sort='server'
        )

        self.platform = Platform.objects.create(name='Linux')
        self.project = Project.objects.create(name='TestProj', pms='apt', architecture='amd64', platform=self.platform)
        self.computer = Computer.objects.create(
            name='pc-01',
            uuid='11111111-1111-1111-1111-111111111111',
            ip_address='10.0.0.1',
            project=self.project,
        )

        self.enabled_tag = ServerAttribute.objects.create(property_att=self.srv_enabled_prop, value='VIP')
        self.disabled_tag = ServerAttribute.objects.create(property_att=self.srv_disabled_prop, value='IGNORED')
        self.computer.tags.add(self.enabled_tag, self.disabled_tag)

        self.stale_attr = Attribute.objects.create(self.net_prop, '192.168.99.0/24')
        self.computer.sync_attributes.add(self.stale_attr)

        self.net_attr = Attribute.objects.create(self.net_prop, '10.0.0.0/24')
        self.domain = Domain.objects.create(name='corp')
        self.domain.included_attributes.add(self.enabled_tag)

        self.set_base = AttributeSet.objects.create(name='BaseSet', enabled=True)
        self.set_base.included_attributes.add(self.net_attr)
        set_base_attr = Attribute.objects.get(property_att=self.set_prop, value='BaseSet')

        self.set_top = AttributeSet.objects.create(name='TopSet', enabled=True)
        self.set_top.included_attributes.add(set_base_attr)

    def _call_attributes(self, claims):
        request = self.factory.post('/api/v1/safe/computers/attributes/', {}, format='json')
        view = SafeComputerViewSet.as_view({'post': 'attributes'})
        with (
            patch.object(SafeComputerViewSet, 'get_claims', return_value=claims),
            patch.object(SafeComputerViewSet, 'verify_computer_identity'),
            patch.object(SafeComputerViewSet, 'verify_mtls_identity'),
            patch.object(SafeComputerViewSet, 'create_response', side_effect=lambda data: data),
            patch('migasfree.client.views.safe.computer.add_computer_message'),
            patch.object(SafeComputerViewSet, 'project', self.project),
        ):
            return view(request)

    def _build_claims(self, sync_attributes):
        return {
            'id': self.computer.id,
            'uuid': self.computer.uuid,
            'name': 'pc-01-renamed',
            'fqdn': 'pc-01.test.local',
            'ip_address': '10.0.0.42',
            'sync_user': 'jdoe',
            'sync_fullname': 'Jane Doe',
            'sync_attributes': sync_attributes,
        }

    def test_full_attributes_sync_and_idempotency(self):
        claims = self._build_claims(
            {
                'NET': '10.0.0.0/24',
                'LST': 'alpha, beta',
                'CDN': 'ubuntu.jammy',
                'TAG': 'SPOOFED_SERVER_PROP',
                'UNKNOWN': 'ignored',
            }
        )

        with CaptureQueriesContext(connection) as ctx:
            response = self._call_attributes(claims)

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.computer.refresh_from_db()

        self.assertEqual(self.computer.name, 'pc-01-renamed')
        self.assertEqual(self.computer.fqdn, 'pc-01.test.local')
        self.assertEqual(self.computer.ip_address, '10.0.0.42')
        self.assertIsNotNone(self.computer.sync_start_date)
        self.assertEqual(self.computer.sync_user.name, 'jdoe')
        self.assertEqual(self.computer.sync_user.fullname, 'Jane Doe')

        assigned = set(self.computer.sync_attributes.values_list('property_att__prefix', 'value'))
        expected = {
            # client properties
            ('NET', '10.0.0.0/24'),
            ('LST', 'alpha'),
            ('LST', 'beta'),
            ('CDN', 'ubuntu'),
            ('CDN', 'ubuntu.jammy'),
            # domain matched via enabled tag
            ('DMN', 'CORP'),
            # enabled server tag only
            ('TAG', 'VIP'),
            # basic attributes
            ('SET', 'All Systems'),
            ('CID', str(self.computer.id)),
            ('PLT', 'Linux'),
            ('IP', '10.0.0.42'),
            ('PRJ', 'TestProj'),
            ('USR', 'jdoe'),
            # transitive attribute sets
            ('SET', 'BaseSet'),
            ('SET', 'TopSet'),
        }
        self.assertEqual(assigned, expected)
        self.assertNotIn(('NET', '192.168.99.0/24'), assigned)
        self.assertNotIn(('TAG', 'SPOOFED_SERVER_PROP'), assigned)
        self.assertNotIn(('OLD', 'IGNORED'), assigned)
        self.assertNotIn(('UNKNOWN', 'ignored'), assigned)
        self.assertGreater(len(ctx), 0)

        first_ids = set(self.computer.sync_attributes.values_list('id', flat=True))
        second_response = self._call_attributes(claims)
        self.assertEqual(second_response.status_code, status.HTTP_201_CREATED)
        second_ids = set(self.computer.sync_attributes.values_list('id', flat=True))
        self.assertEqual(first_ids, second_ids)
