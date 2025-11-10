import threading
import time
import requests
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from db import SessionLocal  # type: ignore  # noqa: E402
from models import ScheduledCall, Config, AuditLog, CallStatus  # type: ignore  # noqa: E402

CALL_API_BASE = "http://localhost:5000"


def get_or_create_config(db: Session) -> Config:
    cfg = db.execute(select(Config)).scalar_one_or_none()
    if not cfg:
        cfg = Config()
        db.add(cfg)
        db.commit()
        db.refresh(cfg)
    return cfg


def log_audit(db: Session, actor: str, action: str, target_table: str, target_id: str, before: dict | None, after: dict | None):
    log = AuditLog(actor=actor, action=action, target_table=target_table, target_id=str(target_id), before=before, after=after)
    db.add(log)
    db.commit()


def initiate_downstream_call(db: Session, call: ScheduledCall, actor: str = "scheduler"):
    try:
        resp = requests.post(f"{CALL_API_BASE}/api/call", json={"phone_number": call.phone_number}, timeout=5)
        if resp.status_code != 201:
            call.status = CallStatus.failed.value
            call.reason = f"Downstream error: {resp.text}"
            call.last_attempt_at = datetime.utcnow()
            db.commit()
            return False
        data = resp.json()
        call.external_call_id = data["call"]["id"]
        call.external_last_status = data["call"]["status"]
        call.status = CallStatus.initiated.value
        call.last_attempt_at = datetime.utcnow()
        db.commit()
        log_audit(db, actor, "trigger_call", "scheduled_calls", call.id, None, call.to_dict())
        return True
    except Exception as e:
        call.status = CallStatus.failed.value
        call.reason = f"Exception: {e}"
        call.last_attempt_at = datetime.utcnow()
        db.commit()
        return False


def poll_downstream_status(db: Session, call: ScheduledCall, _poll_interval: int):
    if not call.external_call_id:
        return
    try:
        resp = requests.get(f"{CALL_API_BASE}/api/call/{call.external_call_id}", timeout=5)
        if resp.status_code != 200:
            return
        data = resp.json()
        status = data["call"]["status"]
        call.external_last_status = status
        if status in {"ringing", "connected"}:
            call.status = status
            db.commit()
        elif status == "completed":
            call.status = CallStatus.completed.value
            db.commit()
        # If downstream fails to find call, ignore; scheduler will retry logic handle separately
    except Exception:
        # swallow polling errors; try next tick
        return


def within_allowed_window(now: datetime, start_hour: int, end_hour: int) -> bool:
    if start_hour is None or end_hour is None:
        return True
    hour = now.hour
    start_hour %= 24
    end_hour %= 24
    if start_hour == end_hour:
        # window covers entire day
        return True
    if start_hour < end_hour:
        return start_hour <= hour < end_hour
    # window wraps past midnight
    return hour >= start_hour or hour < end_hour


def should_retry(call: ScheduledCall, cfg: Config) -> bool:
    if not call.auto_retry_enabled:
        return False
    if call.retry_count >= call.max_retries:
        return False
    # retry window from schedule_time
    if datetime.utcnow() > call.schedule_time + timedelta(minutes=cfg.retry_window_minutes):
        return False
    if call.next_retry_at and datetime.utcnow() < call.next_retry_at:
        return False
    if not within_allowed_window(datetime.utcnow(), cfg.retry_allowed_start_hour, cfg.retry_allowed_end_hour):
        return False
    return call.status in {CallStatus.failed.value}


def scheduler_loop(stop_event: threading.Event):
    while not stop_event.is_set():
        db: Session = SessionLocal()
        try:
            cfg = get_or_create_config(db)

            # Throttling basic per-minute: count initiated in last 60s
            one_min_ago = datetime.utcnow() - timedelta(seconds=60)
            recent_initiated = db.query(ScheduledCall).filter(
                ScheduledCall.last_attempt_at != None,  # noqa: E711
                ScheduledCall.last_attempt_at >= one_min_ago,
                ScheduledCall.status.in_([CallStatus.initiated.value, CallStatus.ringing.value, CallStatus.connected.value]),
            ).count()

            capacity = max(cfg.per_minute_limit - recent_initiated, 0)

            # 1) Poll active calls (initiated→ringing→connected→completed)
            active_calls = db.query(ScheduledCall).filter(
                ScheduledCall.status.in_([CallStatus.initiated.value, CallStatus.ringing.value, CallStatus.connected.value]),
                ScheduledCall.external_call_id != None,  # noqa: E711
            ).all()
            for call in active_calls:
                poll_downstream_status(db, call, cfg.poll_interval_seconds)

            # 2) Initiate due scheduled calls within capacity
            if capacity > 0:
                due_calls = db.query(ScheduledCall).filter(
                    ScheduledCall.status.in_([CallStatus.scheduled.value, CallStatus.queued.value]),
                    ScheduledCall.schedule_time <= datetime.utcnow(),
                ).order_by(ScheduledCall.schedule_time.asc()).limit(capacity).all()
                for call in due_calls:
                    before = call.to_dict()
                    # mark queued→initiated
                    call.status = CallStatus.queued.value
                    db.commit()
                    initiated = initiate_downstream_call(db, call, actor="scheduler")
                    after = call.to_dict()
                    log_audit(db, "scheduler", "auto_initiate", "scheduled_calls", call.id, before, after)

            # 3) Retry failed calls according to policy and capacity
            retry_capacity = max(cfg.per_minute_limit - recent_initiated, 0)
            if retry_capacity > 0:
                failed_calls = db.query(ScheduledCall).filter(
                    ScheduledCall.status == CallStatus.failed.value
                ).order_by(ScheduledCall.updated_at.asc()).limit(retry_capacity).all()
                for call in failed_calls:
                    if should_retry(call, cfg):
                        before = call.to_dict()
                        call.retry_count += 1
                        call.next_retry_at = datetime.utcnow() + timedelta(seconds=cfg.min_retry_delay_seconds)
                        db.commit()
                        initiated = initiate_downstream_call(db, call, actor="auto-retry")
                        after = call.to_dict()
                        log_audit(db, "auto-retry", "retry_initiate", "scheduled_calls", call.id, before, after)

        finally:
            db.close()
        time.sleep(2)


class SchedulerService:
    def __init__(self):
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=scheduler_loop, args=(self._stop_event,), daemon=True)
        self._thread.start()

    def stop(self):
        self._stop_event.set()
        if self._thread:
            self._thread.join(timeout=2)


