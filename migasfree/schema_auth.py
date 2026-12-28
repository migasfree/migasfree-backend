# Copyright (c) 2026 Jose Antonio Chavarría <jachavar@gmail.com>
# Copyright (c) 2026 Alberto Gacías <alberto@migasfree.org>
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

from graphql import GraphQLError


def get_scoped_user(info):
    """Return the authenticated UserProfile for GraphQL resolvers."""
    # Deferred import avoids touching Django's AppRegistry before apps finish loading.
    from migasfree.core.models import UserProfile

    request = getattr(info, 'context', None)
    user = getattr(request, 'user', None)
    if not user or not user.is_authenticated:
        raise GraphQLError('Authentication required.')

    if isinstance(user, UserProfile):
        return user

    return UserProfile.objects.get(pk=user.pk)


def get_authorized_user(info, perm):
    """Return the authenticated UserProfile if it holds the required permission or is superuser."""
    user = get_scoped_user(info)
    if user.is_superuser or user.has_perm(perm):
        return user

    raise GraphQLError('Permission denied.')
