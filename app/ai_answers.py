"""Dashboard actions for AI-answer tracking: edit the buyer questions, reset them, ask now."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Form, Request
from fastapi.responses import RedirectResponse

from app import security, tasks
from app.intel import ai_watch, dataforseo, store
from app.web import flash, message, require_user

router = APIRouter()


@router.post("/ai-questions")
def save_questions(request: Request, questions: str = Form("")):
    user = require_user(request)
    saved = ai_watch.save_user_questions(user, questions)
    flash(request, f"Saved {len(saved)} question{'s' if len(saved) != 1 else ''}. We'll ask them in the next AI check." if saved
          else "No questions saved. Add one question per line.")
    return RedirectResponse("/dashboard#ai", status_code=303)


@router.post("/ai-questions/reset")
def reset_questions(request: Request):
    user = require_user(request)
    qs = ai_watch.reset_questions(user)
    flash(request, "Questions reset to our suggestions from your latest report." if qs else "Run a report on your site first, then we can suggest questions.")
    return RedirectResponse("/dashboard#ai", status_code=303)


@router.post("/ai-check-now")
def ai_check_now(request: Request):
    user = require_user(request)
    if not ai_watch.question_limit(user):
        return message(request, "AI-answer tracking is on paid plans", "Weekly AI-answer tracking starts on the Starter plan.", "/pricing", "See plans")
    if not dataforseo.enabled():
        flash(request, "AI answers need search data, which isn't set up on this server.")
        return RedirectResponse("/dashboard#ai", status_code=303)
    if not security.allow("action_user", str(user["id"])):
        return message(request, "Slow down a little", "Please wait a minute and try again.", "/dashboard", "Back", 429)
    last = store.ai_runs(user["id"], limit=1)
    if last and datetime.fromisoformat(last[0]["run_at"]) > datetime.now(timezone.utc) - timedelta(hours=20):
        flash(request, "AI answers were checked in the last day. Each check costs real money, so it runs at most once a day.")
        return RedirectResponse("/dashboard#ai", status_code=303)
    tasks.enqueue("ai_watch", {"user_id": user["id"]}, dedupe_key=f"ai_watch:{user['id']}", priority=tasks.INTERACTIVE)
    flash(request, "Asking the AI assistants now. Results show here in a few minutes.")
    return RedirectResponse("/dashboard#ai", status_code=303)
