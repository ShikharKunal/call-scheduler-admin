# Call Scheduler Admin App

Admin interface and scheduler to manage outbound calls via the provided Mock Call API at `http://localhost:5000`.

## Features
- List, filter, paginate, sort, and search scheduled calls
- Create, edit, cancel, and immediately trigger scheduled calls
- Automatic retries with configurable limits, delays, and quiet hours
- Bulk actions: cancel, trigger now, mark for retry
- Audit log captures who/when/before/after for every mutation (calls + config)
- Metrics endpoint exposes live counts by status
- Throttling controls (per-minute, per-hour) to protect downstream load
- Background polling keeps local status in sync with external Call API

## Design Decisions & Trade-offs
- **Flask + SQLite**: Lightweight stack delivers quick iteration and portability. SQLite is sufficient for the assignment scope but would be swapped for Postgres in production for concurrency and scaling.
- **Threaded scheduler**: Uses a background thread inside the Flask process for simplicity.
- **Polling vs. webhooks**: Polling every few seconds keeps the state consistent without relying on webhooks that the mock API doesn’t expose. This trades off additional read traffic for implementation simplicity.
- **Config singleton**: Stored in a single table row with runtime edits via the UI. Simple but lacks versioning; audit log mitigates by capturing changes.
- **Auto-retry quiet window**: Start/end hour filters avoid late-night retrials. Hour granularity keeps the UI simple; production might require per-timezone or per-day overrides.
- **Form validation**: Handled server-side with basic checks to avoid adding form libraries. Good enough for MVP; could add client-side validation later.
- **No authentication**: Assumed trusted admin environment. Header `X-Admin-User` stands in for identity so audit trail remains meaningful.

## Trade-offs / Future Enhancements
- Separate worker for scheduling and retries
- Replace polling with push notifications or websockets if the API supported it
- Replace inline JSON metadata entry with structured form inputs
- Add role-based access and per-action permissions
- Use Alembic for real migrations instead of runtime ALTER TABLE guard

## Configuration Summary
- `per_minute_limit` / `per_hour_limit`: throttle admin-initiated and scheduled calls.
- `min_retry_delay_seconds`: minimum backoff for retries.
- `retry_window_minutes`: expiration window after scheduled time for retries.
- `retry_allowed_start_hour` / `retry_allowed_end_hour`: quiet hours to keep retries in daytime.
- `poll_interval_seconds`: frequency for polling downstream call status.

## Instructions to Run

### 1. Start the Mock Call API
From repo root (`/Users/shikharkunalvarma/Downloads/interview-main`):
```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python api_server.py
```

### 2. Start the Admin App (separate terminal)
```bash
cd /Users/shikharkunalvarma/Downloads/interview-main/admin_app
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python app.py
```

Open http://localhost:8000

### 3. Optional Environment Variables
- `ADMIN_APP_DATABASE_URL` defaults to `sqlite:///admin_app.db`. Point it to Postgres/MySQL to persist centrally.
- `CALL_API_BASE` (if needed) can be set to override `http://localhost:5000`.

### 4. Acting User & Audit Trail
- Add header `X-Admin-User: yourname` when using the JSON endpoints. The HTML UI defaults to `admin`.

## Notes
- Scheduler thread runs automatically on app start. Stop the Flask process to stop the scheduler.
- Bulk retry marks items failed and lets the scheduler requeue them within the configured windows.
- Quiet hours block retries outside the allowed window without touching scheduled “first run” calls.
- Metrics available at `/metrics`; audit log at `/audit`; configuration at `/config`.


