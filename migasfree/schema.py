# Copyright (c) 2019-2026 Jose Antonio Chavarría <jachavar@gmail.com>
# Copyright (c) 2019-2026 Alberto Gacías <alberto@migasfree.org>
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
from django.conf import settings
from django.http import JsonResponse
from graphene_django.views import GraphQLView
from graphql import GraphQLError
from graphql.language.ast import FieldNode, FragmentDefinitionNode, InlineFragmentNode
from graphql.validation import NoSchemaIntrospectionCustomRule, ValidationRule, specified_rules
from rest_framework import status
from rest_framework.authentication import TokenAuthentication
from rest_framework.exceptions import AuthenticationFailed
from rest_framework.throttling import UserRateThrottle
from rest_framework_simplejwt.authentication import JWTAuthentication

import migasfree.app_catalog.schema
import migasfree.client.schema
import migasfree.core.schema
import migasfree.device.schema

GRAPHQL_MAX_DEPTH = 8
GRAPHQL_MAX_FIELDS = 100


class _MaxDepthValidationRule(ValidationRule):
    max_depth = GRAPHQL_MAX_DEPTH
    max_fields = GRAPHQL_MAX_FIELDS

    def _measure_node_height(self, node, fragments, visiting, memo):
        selection_set = getattr(node, 'selection_set', None)
        if not selection_set:
            return 0

        max_child = 0
        for selection in selection_set.selections:
            if isinstance(selection, FieldNode):
                if selection.name.value.startswith('__'):
                    continue
                child_height = 1 + self._measure_node_height(selection, fragments, visiting, memo)
            elif isinstance(selection, InlineFragmentNode):
                child_height = self._measure_node_height(selection, fragments, visiting, memo)
            elif hasattr(selection, 'name'):
                frag_name = selection.name.value
                if frag_name in visiting:
                    continue
                if frag_name in memo:
                    child_height = memo[frag_name]
                else:
                    frag = fragments.get(frag_name)
                    if frag:
                        visiting.add(frag_name)
                        try:
                            child_height = self._measure_node_height(frag, fragments, visiting, memo)
                        finally:
                            visiting.discard(frag_name)
                        memo[frag_name] = child_height
                    else:
                        child_height = 0
            else:
                child_height = 0

            if child_height > max_child:
                max_child = child_height

        return max_child

    def _count_fields(self, node, fragments, visiting, memo):
        selection_set = getattr(node, 'selection_set', None)
        if not selection_set:
            return 0

        total = 0
        for selection in selection_set.selections:
            if isinstance(selection, FieldNode):
                if selection.name.value in ('__schema', '__type'):
                    continue
                total += 1 + self._count_fields(selection, fragments, visiting, memo)
            elif isinstance(selection, InlineFragmentNode):
                total += self._count_fields(selection, fragments, visiting, memo)
            elif hasattr(selection, 'name'):
                frag_name = selection.name.value
                if frag_name in visiting:
                    continue
                if frag_name in memo:
                    frag_count = memo[frag_name]
                else:
                    frag = fragments.get(frag_name)
                    if frag:
                        visiting.add(frag_name)
                        try:
                            frag_count = self._count_fields(frag, fragments, visiting, memo)
                        finally:
                            visiting.discard(frag_name)
                        memo[frag_name] = min(frag_count, self.max_fields + 1)
                    else:
                        frag_count = 0
                total += frag_count
            if total > self.max_fields:
                return total

        return total

    def enter_operation_definition(self, node, *_args):
        fragments = {
            defn.name.value: defn
            for defn in self.context.document.definitions
            if isinstance(defn, FragmentDefinitionNode)
        }
        depth = self._measure_node_height(node, fragments, set(), {})
        if depth > self.max_depth:
            self.report_error(
                GraphQLError(f'Query depth {depth} exceeds maximum allowed depth of {self.max_depth}.', nodes=[node])
            )
            return

        field_count = self._count_fields(node, fragments, set(), {})
        if field_count > self.max_fields:
            self.report_error(
                GraphQLError(
                    f'Query field count {field_count} exceeds maximum allowed limit of {self.max_fields}.',
                    nodes=[node],
                )
            )


class AuthenticatedGraphQLView(GraphQLView):
    """GraphQLView requiring Django session, DRF Token, or SimpleJWT authentication."""

    def __init__(self, *args, validation_rules=None, **kwargs):
        if validation_rules is None:
            rules = [*specified_rules, _MaxDepthValidationRule]
            if not settings.DEBUG:
                rules.append(NoSchemaIntrospectionCustomRule)
            validation_rules = tuple(rules)
        super().__init__(*args, validation_rules=validation_rules, **kwargs)

    def _authenticate(self, request):
        user = getattr(request, 'user', None)
        if user and user.is_authenticated:
            return user

        for auth_cls in (TokenAuthentication, JWTAuthentication):
            authenticator = auth_cls()
            try:
                result = authenticator.authenticate(request)
            except AuthenticationFailed:
                return None
            if result is not None:
                request.user = result[0]
                return request.user

        return None

    def dispatch(self, request, *args, **kwargs):
        user = self._authenticate(request)
        if not user or not user.is_authenticated:
            return JsonResponse(
                {'errors': [{'message': 'Authentication credentials were not provided.'}]},
                status=401,
            )

        throttle = UserRateThrottle()
        if not throttle.allow_request(request, self):
            wait = throttle.wait()
            response = JsonResponse(
                {'errors': [{'message': 'Request was throttled.'}]},
                status=status.HTTP_429_TOO_MANY_REQUESTS,
            )
            if wait is not None:
                response['Retry-After'] = str(int(wait))
            return response

        return super().dispatch(request, *args, **kwargs)


class Query(
    migasfree.app_catalog.schema.Query,
    migasfree.core.schema.Query,
    migasfree.client.schema.Query,
    migasfree.device.schema.Query,
    graphene.ObjectType,
):
    pass


schema = graphene.Schema(query=Query)
__all__ = ['AuthenticatedGraphQLView', 'schema']
