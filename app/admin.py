"""A plain admin page for the people listed in ADMIN_EMAILS: users and plans,
background jobs (and their errors), and backups. Everyone else gets a 404."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from app import backup, db, legal, plans, tasks
from app.intel import store as intel_store
from app.web import render, require_admin

router = APIRouter()


@router.get("/admin", response_class=HTMLResponse)
def admin_page(request: Request, jobs: str = ""):
    require_admin(request)
    with db.session() as conn:
        users = [dict(r) for r in conn.execute(
            """SELECT u.*, (SELECT COUNT(*) FROM competitors c WHERE c.user_id = u.id) AS competitors
               FROM users u ORDER BY u.id DESC LIMIT 200""")]
        totals = {
            "users": conn.execute("SELECT COUNT(*) FROM users").fetchone()[0],
            "competitors": conn.execute("SELECT COUNT(*) FROM competitors").fetchone()[0],
            "reports_7d": conn.execute("SELECT COUNT(*) FROM reports WHERE created_at >= datetime('now', '-7 days')").fetchone()[0],
        }
    by_plan: dict[str, int] = {}
    for u in users:
        key = plans.for_user(u).key
        u["effective_plan"] = key
        by_plan[key] = by_plan.get(key, 0) + 1
    mrr = sum(plans.PLANS[k].monthly_gbp * n for k, n in by_plan.items())
    return render(
        request, "admin.html",
        users=users, totals=totals, by_plan=by_plan, mrr=mrr,
        job_stats=tasks.stats(), jobs=tasks.recent(100, status=jobs or None), job_filter=jobs,
        backups=backup.latest(),
        spend=intel_store.spend_by_path(30),
        readiness=legal.readiness(),
    )


@router.post("/admin/jobs/{job_id}/retry")
def retry_job(request: Request, job_id: int):
    require_admin(request)
    with db.session() as conn:
        conn.execute("UPDATE jobs SET status = 'queued', attempts = 0, run_at = ? WHERE id = ? AND status = 'failed'", (db.now(), job_id))
    return RedirectResponse("/admin?jobs=failed", status_code=303)


@router.post("/admin/backup")
def backup_now(request: Request):
    require_admin(request)
    backup.run()
    return RedirectResponse("/admin", status_code=303)
