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
from rest_framework.authentication import TokenAuthentication
from rest_framework.exceptions import AuthenticationFailed
from rest_framework_simplejwt.authentication import JWTAuthentication

import migasfree.app_catalog.schema
import migasfree.client.schema
import migasfree.core.schema
import migasfree.device.schema

GRAPHQL_MAX_DEPTH = 8


class _MaxDepthValidationRule(ValidationRule):
    max_depth = GRAPHQL_MAX_DEPTH

    def _measure_depth(self, node, fragments, depth=0):
        selection_set = getattr(node, 'selection_set', None)
        if not selection_set:
            return depth

        max_child = depth
        for selection in selection_set.selections:
            if isinstance(selection, FieldNode):
                if selection.name.value.startswith('__'):
                    continue
                child_depth = self._measure_depth(selection, fragments, depth + 1)
            elif isinstance(selection, InlineFragmentNode):
                child_depth = self._measure_depth(selection, fragments, depth)
            elif hasattr(selection, 'name'):
                frag = fragments.get(selection.name.value)
                child_depth = self._measure_depth(frag, fragments, depth) if frag else depth
            else:
                child_depth = depth

            if child_depth > max_child:
                max_child = child_depth

        return max_child

    def enter_operation_definition(self, node, *_args):
        fragments = {
            defn.name.value: defn
            for defn in self.context.document.definitions
            if isinstance(defn, FragmentDefinitionNode)
        }
        depth = self._measure_depth(node, fragments, 0)
        if depth > self.max_depth:
            self.report_error(
                GraphQLError(f'Query depth {depth} exceeds maximum allowed depth of {self.max_depth}.', nodes=[node])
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
