from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext

from migasfree.core.models import Attribute, Property, Singularity


def _real_queries(ctx):
    """Exclude EXPLAIN queries injected by django-silk in development settings."""
    return [q for q in ctx if not q['sql'].lstrip().upper().startswith('EXPLAIN ')]


class TestEnabledClientProperties(TestCase):
    def setUp(self):
        self.lang_bash = Property._meta.get_field('language').choices[0][0]
        self.lang_python = Property._meta.get_field('language').choices[1][0]
        self.lang_bash_label = dict(Property._meta.get_field('language').choices)[self.lang_bash]
        self.lang_python_label = dict(Property._meta.get_field('language').choices)[self.lang_python]

        self.prop_alpha = Property.objects.create(
            prefix='ALP',
            name='Alpha',
            enabled=True,
            kind='N',
            sort='client',
            language=self.lang_bash,
            code='echo alpha',
        )
        self.prop_beta = Property.objects.create(
            prefix='BET',
            name='Beta',
            enabled=True,
            kind='N',
            sort='client',
            language=self.lang_bash,
            code='echo beta',
        )
        self.prop_gamma = Property.objects.create(
            prefix='GAM',
            name='Gamma',
            enabled=True,
            kind='N',
            sort='client',
            language=self.lang_python,
            code='print("gamma")',
        )
        # Should never be returned by enabled_client_properties
        Property.objects.create(
            prefix='DIS',
            name='Disabled',
            enabled=False,
            kind='N',
            sort='client',
            language=self.lang_bash,
            code='echo disabled',
        )
        Property.objects.create(
            prefix='BAS',
            name='Basic',
            enabled=True,
            kind='N',
            sort='basic',
            language=self.lang_bash,
            code='echo basic',
        )
        Property.objects.create(
            prefix='SRV',
            name='Server',
            enabled=True,
            kind='N',
            sort='server',
            language=self.lang_bash,
            code='',
        )

        self.attr_inc_1 = Attribute.objects.create(self.prop_alpha, 'inc-1')
        self.attr_inc_2 = Attribute.objects.create(self.prop_alpha, 'inc-2')
        self.attr_exc_1 = Attribute.objects.create(self.prop_alpha, 'exc-1')
        self.attr_exc_2 = Attribute.objects.create(self.prop_alpha, 'exc-2')

    def test_filters_only_enabled_client_properties_in_name_order(self):
        result = Property.enabled_client_properties([])

        self.assertEqual(
            result,
            [
                {'prefix': 'ALP', 'language': self.lang_bash_label, 'code': 'echo alpha'},
                {'prefix': 'BET', 'language': self.lang_bash_label, 'code': 'echo beta'},
                {'prefix': 'GAM', 'language': self.lang_python_label, 'code': 'print("gamma")'},
            ],
        )

    def test_singularity_overrides_language_and_code(self):
        sing = Singularity.objects.create(
            name='alpha-override',
            property_att=self.prop_alpha,
            priority=10,
            enabled=True,
            language=self.lang_python,
            code='print("alpha override")',
        )
        sing.included_attributes.add(self.attr_inc_1)

        result = Property.enabled_client_properties([self.attr_inc_1.id])

        self.assertEqual(
            result[0],
            {'prefix': 'ALP', 'language': self.lang_python_label, 'code': 'print("alpha override")'},
        )
        self.assertEqual(result[1]['code'], 'echo beta')
        self.assertEqual(result[2]['code'], 'print("gamma")')

    def test_disabled_singularity_is_ignored(self):
        sing = Singularity.objects.create(
            name='alpha-disabled',
            property_att=self.prop_alpha,
            priority=100,
            enabled=False,
            language=self.lang_python,
            code='print("disabled")',
        )
        sing.included_attributes.add(self.attr_inc_1)

        result = Property.enabled_client_properties([self.attr_inc_1.id])

        self.assertEqual(result[0]['code'], 'echo alpha')

    def test_highest_priority_singularity_wins(self):
        low = Singularity.objects.create(
            name='alpha-low',
            property_att=self.prop_alpha,
            priority=5,
            enabled=True,
            language=self.lang_bash,
            code='echo low',
        )
        low.included_attributes.add(self.attr_inc_1)

        high = Singularity.objects.create(
            name='alpha-high',
            property_att=self.prop_alpha,
            priority=20,
            enabled=True,
            language=self.lang_python,
            code='print("high")',
        )
        high.included_attributes.add(self.attr_inc_2)

        result = Property.enabled_client_properties([self.attr_inc_1.id, self.attr_inc_2.id])

        self.assertEqual(
            result[0],
            {'prefix': 'ALP', 'language': self.lang_python_label, 'code': 'print("high")'},
        )

    def test_excluded_attribute_falls_back_to_lower_priority(self):
        low = Singularity.objects.create(
            name='beta-low',
            property_att=self.prop_beta,
            priority=5,
            enabled=True,
            language=self.lang_bash,
            code='echo beta-low',
        )
        low.included_attributes.add(self.attr_inc_1)

        high = Singularity.objects.create(
            name='beta-high',
            property_att=self.prop_beta,
            priority=20,
            enabled=True,
            language=self.lang_python,
            code='print("beta-high")',
        )
        high.included_attributes.add(self.attr_inc_1)
        high.excluded_attributes.add(self.attr_exc_1)

        result = Property.enabled_client_properties([self.attr_inc_1.id, self.attr_exc_1.id])

        self.assertEqual(result[1], {'prefix': 'BET', 'language': self.lang_bash_label, 'code': 'echo beta-low'})

    def test_excluded_attribute_with_no_fallback_uses_property_default(self):
        sing = Singularity.objects.create(
            name='gamma-excluded',
            property_att=self.prop_gamma,
            priority=10,
            enabled=True,
            language=self.lang_bash,
            code='echo gamma-override',
        )
        sing.included_attributes.add(self.attr_inc_1)
        sing.excluded_attributes.add(self.attr_exc_1)

        result = Property.enabled_client_properties([self.attr_inc_1.id, self.attr_exc_1.id])

        self.assertEqual(result[2], {'prefix': 'GAM', 'language': self.lang_python_label, 'code': 'print("gamma")'})

    def test_multiple_included_and_excluded_attributes(self):
        sing = Singularity.objects.create(
            name='alpha-multi',
            property_att=self.prop_alpha,
            priority=10,
            enabled=True,
            language=self.lang_python,
            code='print("multi")',
        )
        sing.included_attributes.add(self.attr_inc_1, self.attr_inc_2)
        sing.excluded_attributes.add(self.attr_exc_1, self.attr_exc_2)

        # Matches included, none excluded -> applies
        res_match = Property.enabled_client_properties([self.attr_inc_1.id, self.attr_inc_2.id])
        self.assertEqual(res_match[0]['code'], 'print("multi")')

        # Matches included and one of multiple excluded -> excluded
        res_excluded = Property.enabled_client_properties([self.attr_inc_1.id, self.attr_exc_1.id])
        self.assertEqual(res_excluded[0]['code'], 'echo alpha')

    def test_query_count_is_constant(self):
        for idx in range(10):
            prop = Property.objects.create(
                prefix=f'P{idx:02d}',
                name=f'Extra {idx:02d}',
                enabled=True,
                kind='N',
                sort='client',
                language=self.lang_bash,
                code=f'echo {idx}',
            )
            sing = Singularity.objects.create(
                name=f'sing-extra-{idx:02d}',
                property_att=prop,
                priority=10,
                enabled=True,
                language=self.lang_python,
                code=f'print({idx})',
            )
            sing.included_attributes.add(self.attr_inc_1)

        with CaptureQueriesContext(connection) as ctx:
            result = Property.enabled_client_properties([self.attr_inc_1.id])

        self.assertEqual(len(result), 13)
        self.assertLessEqual(len(_real_queries(ctx)), 2)

    def test_singularity_without_included_attributes_never_matches(self):
        Singularity.objects.create(
            name='alpha-no-included',
            property_att=self.prop_alpha,
            priority=99,
            enabled=True,
            language=self.lang_python,
            code='print("should not match")',
        )

        result = Property.enabled_client_properties([self.attr_inc_1.id])

        self.assertEqual(result[0]['code'], 'echo alpha')

    def test_same_priority_tie_breaker_is_deterministic(self):
        first = Singularity.objects.create(
            name='alpha-tie-b',
            property_att=self.prop_alpha,
            priority=10,
            enabled=True,
            language=self.lang_python,
            code='print("first")',
        )
        first.included_attributes.add(self.attr_inc_1)

        second = Singularity.objects.create(
            name='alpha-tie-a',
            property_att=self.prop_alpha,
            priority=10,
            enabled=True,
            language=self.lang_bash,
            code='echo second',
        )
        second.included_attributes.add(self.attr_inc_2)

        result = Property.enabled_client_properties([self.attr_inc_1.id, self.attr_inc_2.id])

        self.assertEqual(result[0]['code'], 'print("first")')

    def test_accepts_generator_and_none_attributes(self):
        sing = Singularity.objects.create(
            name='alpha-gen',
            property_att=self.prop_alpha,
            priority=10,
            enabled=True,
            language=self.lang_python,
            code='print("from generator")',
        )
        sing.included_attributes.add(self.attr_inc_1)

        gen_result = Property.enabled_client_properties(x for x in [self.attr_inc_1.id])
        self.assertEqual(gen_result[0]['code'], 'print("from generator")')

        none_result = Property.enabled_client_properties(None)
        self.assertEqual(none_result[0]['code'], 'echo alpha')
        self.assertEqual(len(none_result), 3)
