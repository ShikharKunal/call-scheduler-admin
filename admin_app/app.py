import os
import sys
import json
from datetime import datetime

from flask import Flask, render_template, request, redirect, url_for, jsonify
from flask_cors import CORS
from sqlalchemy import or_, desc, asc, inspect, text

APP_DIR = os.path.dirname(os.path.abspath(__file__))
if APP_DIR not in sys.path:
    sys.path.insert(0, APP_DIR)

from db import engine, Base, SessionLocal  # type: ignore  # noqa: E402
from models import ScheduledCall, AuditLog, Config, CallStatus  # type: ignore  # noqa: E402
from scheduler import SchedulerService, initiate_downstream_call, get_or_create_config  # type: ignore  # noqa: E402

app = Flask(__name__, template_folder="templates", static_folder="static")
CORS(app)

# Initialize DB
Base.metadata.create_all(bind=engine)


def ensure_schema():
    inspector = inspect(engine)
    columns = {col["name"] for col in inspector.get_columns("config")}
    with engine.begin() as conn:
        if "retry_allowed_start_hour" not in columns:
            conn.execute(text("ALTER TABLE config ADD COLUMN retry_allowed_start_hour INTEGER DEFAULT 8"))
        if "retry_allowed_end_hour" not in columns:
            conn.execute(text("ALTER TABLE config ADD COLUMN retry_allowed_end_hour INTEGER DEFAULT 20"))


ensure_schema()

# Start scheduler
scheduler = SchedulerService()
scheduler.start()


def get_actor() -> str:
    # Minimal "auth": take from header X-Admin-User or default "admin"
    return request.headers.get("X-Admin-User", "admin")


def log_audit(actor: str, action: str, before: dict | None, after: dict | None, target_id: str):
    db = SessionLocal()
    try:
        log = AuditLog(actor=actor, action=action, target_table="scheduled_calls", target_id=str(target_id), before=before, after=after)
        db.add(log)
        db.commit()
    finally:
        db.close()


@app.route("/")
def home():
    return redirect(url_for("list_calls"))


@app.route("/calls")
def list_calls():
    db = SessionLocal()
    try:
        q = request.args.get("q", "").strip()
        status = request.args.get("status", "").strip()
        sort = request.args.get("sort", "schedule_time")
        order = request.args.get("order", "asc")
        page = int(request.args.get("page", "1"))
        page_size = int(request.args.get("page_size", "10"))

        query = db.query(ScheduledCall)

        if q:
            like = f"%{q}%"
            query = query.filter(or_(ScheduledCall.phone_number.like(like), ScheduledCall.reason.like(like)))
        if status:
            query = query.filter(ScheduledCall.status == status)

        if sort in {"schedule_time", "created_at", "updated_at", "status"}:
            sort_col = getattr(ScheduledCall, sort)
            query = query.order_by(asc(sort_col) if order == "asc" else desc(sort_col))
        else:
            query = query.order_by(asc(ScheduledCall.schedule_time))

        total = query.count()
        items = query.offset((page - 1) * page_size).limit(page_size).all()

        statuses = [s.value for s in CallStatus]
        return render_template("calls_list.html", calls=items, total=total, page=page, page_size=page_size, q=q, status=status, statuses=statuses, sort=sort, order=order)
    finally:
        db.close()


@app.route("/calls/new", methods=["GET", "POST"])
def new_call():
    if request.method == "GET":
        return render_template("call_edit.html", call=None, form=None, errors=None)
    db = SessionLocal()
    try:
        actor = get_actor()
        phone_number = request.form.get("phone_number", "").strip()
        schedule_time_str = request.form.get("schedule_time", "").strip()
        metadata_str = request.form.get("metadata", "").strip() or "{}"
        form_state = {
            "phone_number": phone_number,
            "schedule_time": schedule_time_str,
            "metadata": metadata_str,
        }
        errors: list[str] = []

        if not phone_number:
            errors.append("Phone number is required.")

        try:
            schedule_time = datetime.fromisoformat(schedule_time_str)
        except ValueError:
            schedule_time = None
            errors.append("Schedule time must be in ISO format (e.g. 2025-11-10T14:30:00).")

        try:
            metadata = json.loads(metadata_str or "{}")
        except json.JSONDecodeError:
            metadata = None
            errors.append("Metadata must be valid JSON.")
        else:
            if metadata is not None and not isinstance(metadata, dict):
                errors.append("Metadata must be a JSON object.")
                metadata = None

        if errors or schedule_time is None or metadata is None:
            return render_template("call_edit.html", call=None, form=form_state, errors=errors)

        sc = ScheduledCall(
            phone_number=phone_number,
            schedule_time=schedule_time,
            status=CallStatus.scheduled.value,
            metadata_json=metadata,
        )
        db.add(sc)
        db.commit()
        db.refresh(sc)
        log_audit(actor, "create", None, sc.to_dict(), sc.id)
        return redirect(url_for("list_calls"))
    finally:
        db.close()


@app.route("/calls/<int:call_id>/edit", methods=["GET", "POST"])
def edit_call(call_id: int):
    db = SessionLocal()
    try:
        call = db.query(ScheduledCall).filter(ScheduledCall.id == call_id).first()
        if not call:
            return "Not found", 404
        if request.method == "GET":
            return render_template("call_edit.html", call=call, form=None, errors=None)
        actor = get_actor()
        before = call.to_dict()
        phone_number = request.form.get("phone_number", "").strip()
        schedule_time_str = request.form.get("schedule_time", "").strip()
        metadata_str = request.form.get("metadata", "").strip() or "{}"
        form_state = {
            "phone_number": phone_number,
            "schedule_time": schedule_time_str,
            "metadata": metadata_str,
        }
        errors: list[str] = []

        if not phone_number:
            errors.append("Phone number is required.")

        try:
            schedule_time = datetime.fromisoformat(schedule_time_str)
        except ValueError:
            schedule_time = None
            errors.append("Schedule time must be in ISO format (e.g. 2025-11-10T14:30:00).")

        try:
            metadata = json.loads(metadata_str or "{}")
        except json.JSONDecodeError:
            metadata = None
            errors.append("Metadata must be valid JSON.")
        else:
            if metadata is not None and not isinstance(metadata, dict):
                errors.append("Metadata must be a JSON object.")
                metadata = None

        if errors or schedule_time is None or metadata is None:
            db.rollback()
            return render_template("call_edit.html", call=call, form=form_state, errors=errors)

        call.phone_number = phone_number
        call.schedule_time = schedule_time
        call.metadata_json = metadata
        db.commit()
        after = call.to_dict()
        log_audit(actor, "edit", before, after, call.id)
        return redirect(url_for("list_calls"))
    finally:
        db.close()


@app.route("/calls/<int:call_id>/cancel", methods=["POST"])
def cancel_call(call_id: int):
    db = SessionLocal()
    try:
        actor = get_actor()
        call = db.query(ScheduledCall).filter(ScheduledCall.id == call_id).first()
        if not call:
            return "Not found", 404
        before = call.to_dict()
        call.status = CallStatus.canceled.value
        call.reason = request.form.get("reason", "") or "Canceled by admin"
        db.commit()
        log_audit(actor, "cancel", before, call.to_dict(), call.id)
        return redirect(url_for("list_calls"))
    finally:
        db.close()


@app.route("/calls/<int:call_id>/trigger", methods=["POST"])
def trigger_call(call_id: int):
    db = SessionLocal()
    try:
        actor = get_actor()
        call = db.query(ScheduledCall).filter(ScheduledCall.id == call_id).first()
        if not call:
            return "Not found", 404
        before = call.to_dict()
        # Allow trigger from scheduled/queued/failed
        call.status = CallStatus.queued.value
        db.commit()
        initiate_downstream_call(db, call, actor=actor)
        log_audit(actor, "trigger_now", before, call.to_dict(), call.id)
        return redirect(url_for("list_calls"))
    finally:
        db.close()


@app.route("/calls/bulk", methods=["POST"])
def bulk_actions():
    db = SessionLocal()
    try:
        actor = get_actor()
        action = request.form.get("action")
        ids = request.form.getlist("ids")
        if not ids:
            return redirect(url_for("list_calls"))
        calls = db.query(ScheduledCall).filter(ScheduledCall.id.in_(ids)).all()
        for call in calls:
            before = call.to_dict()
            if action == "bulk_cancel":
                call.status = CallStatus.canceled.value
                call.reason = "Bulk cancel by admin"
                db.commit()
                log_audit(actor, "bulk_cancel", before, call.to_dict(), call.id)
            elif action == "bulk_retry":
                call.status = CallStatus.failed.value
                call.next_retry_at = datetime.utcnow()
                db.commit()
                log_audit(actor, "bulk_retry_mark", before, call.to_dict(), call.id)
            elif action == "bulk_trigger":
                call.status = CallStatus.queued.value
                db.commit()
                initiate_downstream_call(db, call, actor=actor)
                log_audit(actor, "bulk_trigger", before, call.to_dict(), call.id)
        return redirect(url_for("list_calls"))
    finally:
        db.close()


@app.route("/metrics")
def metrics():
    db = SessionLocal()
    try:
        counts = {}
        for s in CallStatus:
            counts[s.value] = db.query(ScheduledCall).filter(ScheduledCall.status == s.value).count()
        return jsonify({"counts": counts})
    finally:
        db.close()


@app.route("/config", methods=["GET", "POST"])
def config():
    db = SessionLocal()
    try:
        cfg = get_or_create_config(db)
        if cfg.retry_allowed_start_hour is None:
            cfg.retry_allowed_start_hour = 8
        if cfg.retry_allowed_end_hour is None:
            cfg.retry_allowed_end_hour = 20
        db.commit()
        if request.method == "GET":
            return render_template("config.html", cfg=cfg)
        actor = get_actor()
        before = cfg.to_dict()
        cfg.per_minute_limit = int(request.form.get("per_minute_limit", cfg.per_minute_limit))
        cfg.per_hour_limit = int(request.form.get("per_hour_limit", cfg.per_hour_limit))
        cfg.min_retry_delay_seconds = int(request.form.get("min_retry_delay_seconds", cfg.min_retry_delay_seconds))
        cfg.retry_window_minutes = int(request.form.get("retry_window_minutes", cfg.retry_window_minutes))
        cfg.poll_interval_seconds = int(request.form.get("poll_interval_seconds", cfg.poll_interval_seconds))
        cfg.retry_allowed_start_hour = int(request.form.get("retry_allowed_start_hour", cfg.retry_allowed_start_hour))
        cfg.retry_allowed_end_hour = int(request.form.get("retry_allowed_end_hour", cfg.retry_allowed_end_hour))
        db.commit()
        after = cfg.to_dict()
        # store config audit
        log = AuditLog(actor=actor, action="config_update", target_table="config", target_id="singleton", before=before, after=after)
        db.add(log)
        db.commit()
        return redirect(url_for("config"))
    finally:
        db.close()


@app.route("/audit")
def audit():
    db = SessionLocal()
    try:
        logs = db.query(AuditLog).order_by(AuditLog.created_at.desc()).limit(200).all()
        return render_template("audit.html", logs=logs)
    finally:
        db.close()


if __name__ == "__main__":
    app.run(port=8000, debug=True)


