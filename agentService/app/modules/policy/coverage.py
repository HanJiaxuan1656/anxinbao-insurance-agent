"""保单读模型与两条报案路径共用的保障时间判断，不在查询时改写历史记录。"""

from datetime import datetime, timezone

from .models import Policy


def as_utc(value: datetime) -> datetime:
    # SQLite 离线库读回的时间没有时区，存入时统一为 UTC。
    return value.astimezone(timezone.utc) if value.tzinfo else value.replace(tzinfo=timezone.utc)


def current_status(policy: Policy, *, now: datetime | None = None) -> str:
    if policy.status != 'active':
        return policy.status
    now = as_utc(now) if now else datetime.now(timezone.utc)
    if now < as_utc(policy.effective_at):
        return 'pending'
    if policy.expires_at and now >= as_utc(policy.expires_at):
        return 'expired'
    return 'active'


def can_report(policy: Policy, incident_at: datetime | None, *, now: datetime | None = None) -> bool:
    now = as_utc(now) if now else datetime.now(timezone.utc)
    status = current_status(policy, now=now)
    if incident_at is None:
        return status == 'active'
    if status == 'expired' and (not policy.expires_at or as_utc(policy.expires_at) > now):
        return False
    if status not in ('active', 'expired'):
        return False
    incident = as_utc(incident_at)
    return (as_utc(policy.effective_at) <= incident <= now
            and (policy.expires_at is None or incident < as_utc(policy.expires_at)))
