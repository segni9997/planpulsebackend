from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('planning', '0002_status_threshold'),
    ]

    operations = [
        migrations.AddField(
            model_name='statusthreshold',
            name='on_track_color',
            field=models.CharField(default='#14958a', max_length=7),
        ),
        migrations.AddField(
            model_name='statusthreshold',
            name='at_risk_color',
            field=models.CharField(default='#d98b2b', max_length=7),
        ),
        migrations.AddField(
            model_name='statusthreshold',
            name='lagging_color',
            field=models.CharField(default='#c9453a', max_length=7),
        ),
    ]
