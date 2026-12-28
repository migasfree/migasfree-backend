# Copyright (c) 2015-2026 Jose Antonio Chavarría <jachavar@gmail.com>
# Copyright (c) 2015-2026 Alberto Gacías <alberto@migasfree.org>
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

"""
Domain and Scope serializers.
"""

from django.utils.translation import gettext_lazy as _
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from ..models import Attribute, Domain, Scope
from .base import AttributeRepresentationMixin
from .property import AttributeInfoSerializer


class DomainInfoSerializer(serializers.ModelSerializer):
    class Meta:
        model = Domain
        fields = ('id', 'name')


class DomainListSerializer(serializers.ModelSerializer):
    class Meta:
        model = Domain
        fields = ('id', 'name', 'comment')


class DomainSerializer(serializers.ModelSerializer):
    included_attributes = AttributeInfoSerializer(many=True, read_only=True)
    excluded_attributes = AttributeInfoSerializer(many=True, read_only=True)
    tags = AttributeInfoSerializer(many=True, read_only=True)
    domain_admins = serializers.SerializerMethodField()

    @extend_schema_field(serializers.ListField)
    def get_domain_admins(self, obj):
        return obj.get_domain_admins()

    class Meta:
        model = Domain
        fields = '__all__'


class DomainWriteSerializer(serializers.ModelSerializer):
    domain_admins = serializers.ListField(child=serializers.IntegerField(), allow_empty=True, write_only=True)

    def to_representation(self, obj):
        # Import here to avoid circular dependency
        from .user import UserProfileInfoSerializer

        representation = super().to_representation(obj)

        representation['included_attributes'] = [
            AttributeInfoSerializer(item).data for item in obj.included_attributes.all()
        ]

        representation['excluded_attributes'] = [
            AttributeInfoSerializer(item).data for item in obj.excluded_attributes.all()
        ]

        representation['tags'] = [AttributeInfoSerializer(item).data for item in obj.tags.all()]

        representation['domain_admins'] = [UserProfileInfoSerializer(item).data for item in obj.domains.all()]

        return representation

    def create(self, validated_data):
        users = validated_data.pop('domain_admins', None)
        instance = super().create(validated_data)
        instance.update_domain_admins(users)

        return instance

    def update(self, instance, validated_data):
        users = validated_data.pop('domain_admins', None)
        instance = super().update(instance, validated_data)
        instance.update_domain_admins(users)

        return instance

    class Meta:
        model = Domain
        fields = ('id', 'name', 'comment', 'included_attributes', 'excluded_attributes', 'tags', 'domain_admins')


class ScopeInfoSerializer(serializers.ModelSerializer):
    class Meta:
        model = Scope
        fields = ('id', 'name')


class ScopeListSerializer(serializers.ModelSerializer):
    # Import UserProfileInfoSerializer dynamically to avoid circular import
    def to_representation(self, instance):
        from .user import UserProfileInfoSerializer

        representation = super().to_representation(instance)
        if instance.user:
            representation['user'] = UserProfileInfoSerializer(instance.user).data
        if instance.domain:
            representation['domain'] = DomainInfoSerializer(instance.domain).data
        return representation

    class Meta:
        model = Scope
        fields = ('id', 'name', 'user', 'domain')


class ScopeSerializer(serializers.ModelSerializer):
    included_attributes = AttributeInfoSerializer(many=True, read_only=True)
    excluded_attributes = AttributeInfoSerializer(many=True, read_only=True)

    def to_representation(self, instance):
        from .user import UserProfileInfoSerializer

        representation = super().to_representation(instance)
        if instance.user:
            representation['user'] = UserProfileInfoSerializer(instance.user).data
        if instance.domain:
            representation['domain'] = DomainInfoSerializer(instance.domain).data
        return representation

    class Meta:
        model = Scope
        fields = '__all__'


class ScopeWriteSerializer(AttributeRepresentationMixin, serializers.ModelSerializer):
    def to_internal_value(self, data):
        request = self.context.get('request')
        user = getattr(request, 'user', None)
        if (
            self.instance is None
            and user
            and user.is_authenticated
            and not user.is_superuser
            and isinstance(data, dict)
            and data.get('user') is None
        ):
            data = data.copy()
            data['user'] = user.pk
        return super().to_internal_value(data)

    def validate(self, attrs):
        request = self.context.get('request')
        user = getattr(request, 'user', None)
        if not user or not user.is_authenticated:
            raise serializers.ValidationError(_('Authentication required to modify scopes.'))

        if not user.is_superuser:
            profile = user.userprofile
            if 'user' in attrs and attrs['user'] is not None and attrs['user'].pk != user.pk:
                raise serializers.ValidationError({'user': _('You cannot assign a scope to another user.')})
            attrs['user'] = profile

            has_domains = profile.domains.exists()
            new_domain = attrs.get('domain', self.instance.domain if self.instance else None)
            if has_domains and new_domain is None:
                raise serializers.ValidationError({'domain': _('Users assigned to domains must specify a domain.')})
            if new_domain is not None and not profile.domains.filter(pk=new_domain.pk).exists():
                raise serializers.ValidationError({'domain': _('You cannot select a domain you do not belong to.')})

            allowed_att_ids = set(Attribute.objects.scope(profile).values_list('id', flat=True))
            for field in ('included_attributes', 'excluded_attributes'):
                if field in attrs:
                    requested_ids = {att.id for att in attrs[field]}
                    if requested_ids - allowed_att_ids:
                        raise serializers.ValidationError(
                            {field: _('You cannot include attributes outside your scope.')}
                        )
        elif self.instance is None and attrs.get('user') is None:
            raise serializers.ValidationError({'user': _('This field is required.')})

        return super().validate(attrs)

    def to_representation(self, obj):
        from .user import UserProfileInfoSerializer

        representation = super().to_representation(obj)

        if obj.user:
            representation['user'] = UserProfileInfoSerializer(obj.user).data

        if obj.domain:
            representation['domain'] = DomainInfoSerializer(obj.domain).data

        return representation

    class Meta:
        model = Scope
        fields = '__all__'
        extra_kwargs = {'user': {'required': False}}
