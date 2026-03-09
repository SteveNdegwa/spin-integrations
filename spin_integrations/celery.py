import os

from celery import Celery

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'spin_integrations.settings')

app = Celery('spin_integrations')
app.config_from_object('django.conf:settings', namespace='CELERY')
app.conf.task_default_queue = 'spin_integrations_queue'
app.autodiscover_tasks()