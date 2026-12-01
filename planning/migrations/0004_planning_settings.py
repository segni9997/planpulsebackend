from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ('organization', '0002_subcity'),
        ('planning', '0003_status_threshold_colors'),
    ]

    operations = [
        migrations.CreateModel(
            name='PlanningSettings',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('year_start_month', models.PositiveSmallIntegerField(default=1)),
                ('year_start_day', models.PositiveSmallIntegerField(default=1)),
                ('quarters_per_year', models.PositiveSmallIntegerField(default=4)),
                ('weeks_per_quarter', models.PositiveSmallIntegerField(default=12)),
                ('week_start_day', models.PositiveSmallIntegerField(default=0)),
                ('deadline_hour', models.PositiveSmallIntegerField(default=23)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('tenant', models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, related_name='planning_settings', to='organization.tenant')),
            ],
            options={
                'verbose_name': 'planning settings',
                'verbose_name_plural': 'planning settings',
            },
        ),
    ]
