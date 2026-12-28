from django.db import migrations

PLAY_VIEW_PERMISSIONS = (
    ('client', 'view_computer'),
    ('core', 'view_attribute'),
    ('device', 'view_device'),
    ('device', 'view_logical'),
    ('app_catalog', 'view_category'),
    ('app_catalog', 'view_application'),
)

READER_VIEW_PERMISSIONS = (
    ('core', 'view_singularity'),
    ('core', 'view_internalsource'),
    ('core', 'view_externalsource'),
    ('core', 'view_serverproperty'),
    ('core', 'view_clientproperty'),
    ('core', 'view_serverattribute'),
    ('core', 'view_clientattribute'),
)


def _get_permissions(apps, spec):
    Permission = apps.get_model('auth', 'Permission')
    perms = []
    for app_label, codename in spec:
        perm = Permission.objects.filter(content_type__app_label=app_label, codename=codename).first()
        if perm:
            perms.append(perm)
    return perms


def grant_minimal_view_permissions(apps, schema_editor):
    Group = apps.get_model('auth', 'Group')
    UserProfile = apps.get_model('core', 'UserProfile')

    play_user = UserProfile.objects.filter(username='migasfree-play').first()
    if play_user:
        play_perms = _get_permissions(apps, PLAY_VIEW_PERMISSIONS)
        if play_perms:
            play_user.user_permissions.add(*play_perms)

    reader_group = Group.objects.filter(name='Reader').first()
    if reader_group:
        reader_perms = _get_permissions(apps, READER_VIEW_PERMISSIONS)
        if reader_perms:
            reader_group.permissions.add(*reader_perms)


def revoke_minimal_view_permissions(apps, schema_editor):
    Group = apps.get_model('auth', 'Group')
    UserProfile = apps.get_model('core', 'UserProfile')

    play_user = UserProfile.objects.filter(username='migasfree-play').first()
    if play_user:
        play_perms = _get_permissions(apps, PLAY_VIEW_PERMISSIONS)
        if play_perms:
            play_user.user_permissions.remove(*play_perms)

    reader_group = Group.objects.filter(name='Reader').first()
    if reader_group:
        reader_perms = _get_permissions(apps, READER_VIEW_PERMISSIONS)
        if reader_perms:
            reader_group.permissions.remove(*reader_perms)


class Migration(migrations.Migration):
    dependencies = [
        ('core', '0011_remove_project_base_os'),
    ]

    operations = [
        migrations.RunPython(grant_minimal_view_permissions, revoke_minimal_view_permissions),
    ]
