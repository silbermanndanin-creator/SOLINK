"""Durable background processing (Celery + Redis). In development/tests tasks run inline (SV_TASKS_EAGER=true)."""
from celery import Celery
from celery.schedules import crontab

from app.core.config import get_settings

s = get_settings()
celery = Celery("storevision", broker=s.redis_url, backend=s.redis_url, include=["app.workers.tasks"])
celery.conf.update(
    task_acks_late=True, task_reject_on_worker_lost=True, worker_prefetch_multiplier=1, timezone="UTC",
    task_always_eager=s.tasks_eager, task_eager_propagates=True,
    beat_schedule={
        "folder-imports": {"task": "app.workers.tasks.scan_folders", "schedule": 300.0},
        "escalate-notifications": {"task": "app.workers.tasks.escalate", "schedule": 600.0},
        "media-maintenance": {"task": "app.workers.tasks.media_maintenance", "schedule": 60.0,
                              "options": {"expires": 55}},
        "analytics": {"task": "app.workers.tasks.analytics_run", "schedule": 60.0, "options": {"expires": 55}},
        "retention": {"task": "app.workers.tasks.enforce_retention", "schedule": crontab(minute=17, hour="*/6")},
        "scheduled-reports": {"task": "app.workers.tasks.run_report_schedules", "schedule": crontab(minute=5)},
    },
)
