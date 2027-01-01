"""Code Doctor Phase 2 — Flask + SQLAlchemy backend (SQLite local, PostgreSQL cloud-ready)."""

from __future__ import annotations

import difflib
import logging
import os
import re
import secrets
from functools import wraps
from pathlib import Path

from dotenv import load_dotenv
from flask import Flask, jsonify, render_template, request, session
from sqlalchemy import event, func
from sqlalchemy.engine import Engine
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import check_password_hash, generate_password_hash

from analyzer import (
    SEVERITY_COST,
    SEVERITY_RANK,
    VALID_SEVERITIES,
    analyze_code,
    analyze_with_groq,
    validate_regex,
)
from models import Analysis, Finding, Language, Rule, Snippet, User, db
from seed import DEMO_EMAIL, seed_database

BASE_DIR = Path(__file__).resolve().parent
# Load local overrides first (real host env vars always take precedence).
load_dotenv(BASE_DIR / ".env.local")
load_dotenv(BASE_DIR / ".env")
logger = logging.getLogger(__name__)

MAX_CODE_CHARS = 100_000
MAX_CODE_LINES = 5_000
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
VALID_STATUSES = {"open", "resolved", "ignored"}


@event.listens_for(Engine, "connect")
def _enable_sqlite_foreign_keys(dbapi_connection, _connection_record):
    """Ensure SQLite enforces ON DELETE CASCADE / SET NULL foreign key rules."""
    if dbapi_connection.__class__.__module__.startswith("sqlite3"):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()


def _normalize_database_url(raw_url: str | None) -> str:
    raw_url = (raw_url or "").strip()
    if not raw_url:
        instance_dir = BASE_DIR / "instance"
        instance_dir.mkdir(exist_ok=True)
        return f"sqlite:///{(instance_dir / 'codedoctor.db').as_posix()}"
    if raw_url.startswith("postgres://"):
        return raw_url.replace("postgres://", "postgresql://", 1)
    return raw_url


def create_app(test_config: dict | None = None) -> Flask:
    app = Flask(__name__, static_folder="static", template_folder="templates")

    is_prod = os.getenv("FLASK_ENV", "").lower() == "production" or os.getenv("RENDER", "") == "true"
    if is_prod:
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
    env_secret = os.getenv("SECRET_KEY", "").strip()
    if is_prod and not env_secret:
        logger.warning("SECRET_KEY is not set in production! Sessions will reset on restart.")
    secret = env_secret or secrets.token_hex(32)
    database_url = _normalize_database_url(os.getenv("DATABASE_URL"))

    app.config.update(
        SECRET_KEY=secret,
        SQLALCHEMY_DATABASE_URI=database_url,
        SQLALCHEMY_TRACK_MODIFICATIONS=False,
        SQLALCHEMY_ENGINE_OPTIONS={"pool_pre_ping": True} if database_url.startswith("postgresql") else {},
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=is_prod or os.getenv("COOKIE_SECURE", "0") == "1",
        MAX_CONTENT_LENGTH=512 * 1024,
        GROQ_API_KEY=os.getenv("GROQ_API_KEY", "").strip(),
        GROQ_MODEL=os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile").strip() or "llama-3.3-70b-versatile",
        DEMO_ENABLED=os.getenv("DEMO_ENABLED", "1") != "0",
    )
    if test_config:
        app.config.update(test_config)

    db.init_app(app)

    with app.app_context():
        db.create_all()
        seed_database(create_demo=app.config["DEMO_ENABLED"])

    def db_backend() -> str:
        uri = app.config["SQLALCHEMY_DATABASE_URI"]
        if uri.startswith("postgresql"):
            return "postgresql"
        return "sqlite"

    def current_user() -> User | None:
        uid = session.get("user_id")
        if not uid:
            return None
        return db.session.get(User, uid)

    def require_auth(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            user = current_user()
            if not user:
                return jsonify({"error": "Please sign in to access this feature."}), 401
            return fn(user, *args, **kwargs)

        return wrapper

    def get_json_body() -> dict:
        return request.get_json(silent=True) or {}

    def get_rules_for_user(user: User | None, language_id: int) -> list[Rule]:
        query = Rule.query.filter((Rule.language_id.is_(None)) | (Rule.language_id == language_id))
        if user:
            query = query.filter((Rule.is_builtin.is_(True)) | (Rule.user_id == user.id))
        else:
            query = query.filter(Rule.is_builtin.is_(True))
        return query.order_by(Rule.is_builtin.desc(), Rule.id.asc()).all()

    def validate_code_input(code: str, lang_name: str) -> tuple[Language | None, str | None]:
        if not isinstance(code, str) or not code.strip():
            return None, "Paste code, upload a file, or load a sample first."
        if len(code) > MAX_CODE_CHARS or len(code.split("\n")) > MAX_CODE_LINES:
            return None, "Use a snippet up to 100,000 characters and 5,000 lines."
        lang = Language.query.filter_by(name=lang_name).first()
        if not lang:
            return None, "Unsupported programming language."
        return lang, None

    def persist_analysis(
        user: User,
        lang: Language,
        title: str,
        code: str,
        result: dict,
        snippet_id: int | None = None,
        engine: str = "static",
        ai_model: str | None = None,
        ai_summary: str | None = None,
    ) -> Analysis:
        linked_snippet_id = None
        if snippet_id:
            snip = Snippet.query.filter_by(id=snippet_id, user_id=user.id).first()
            if snip:
                linked_snippet_id = snip.id

        analysis = Analysis(
            user_id=user.id,
            snippet_id=linked_snippet_id,
            language_id=lang.id,
            title=(title or f"{lang.name} Check").strip()[:120] or f"{lang.name} Check",
            source_code=code,
            engine=engine,
            ai_model=ai_model,
            ai_summary=ai_summary,
            score=result["score"],
            error_count=result["error_count"],
            warning_count=result["warning_count"],
            suggestion_count=result["suggestion_count"],
        )
        db.session.add(analysis)
        db.session.flush()

        for f in result["findings"]:
            db.session.add(
                Finding(
                    analysis_id=analysis.id,
                    rule_id=f.get("rule_id"),
                    source=f.get("source", "static"),
                    severity=f["severity"],
                    line_number=f["line_number"],
                    title=f["title"],
                    message=f["message"],
                    suggestion=f.get("suggestion"),
                    status="open",
                )
            )
        db.session.commit()
        return analysis

    # --- Pages ---

    @app.get("/")
    def index():
        return render_template(
            "index.html",
            db_backend=db_backend(),
            ai_configured=bool(app.config["GROQ_API_KEY"]),
            demo_enabled=app.config["DEMO_ENABLED"],
        )

    @app.get("/reports/<int:analysis_id>")
    def printable_report(analysis_id: int):
        user = current_user()
        if not user:
            return render_template("report.html", error="Please sign in to view or print this report."), 401
        analysis = Analysis.query.filter_by(id=analysis_id, user_id=user.id).first()
        if not analysis:
            return render_template("report.html", error="Analysis report not found."), 404
        return render_template(
            "report.html",
            error=None,
            analysis=analysis,
            owner=user,
            db_backend=db_backend(),
        )

    # --- Security header hardening ---

    @app.after_request
    def add_security_headers(resp):
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        resp.headers.setdefault("Referrer-Policy", "same-origin")
        return resp

    # --- Health & bootstrap ---

    @app.get("/api/health")
    def health():
        return jsonify({
            "ok": True,
            "db_backend": db_backend(),
            "ai_configured": bool(app.config["GROQ_API_KEY"]),
        })

    @app.get("/api/bootstrap")
    def bootstrap():
        user = current_user()
        langs = Language.query.order_by(Language.id.asc()).all()
        return jsonify({
            "user": user.to_dict() if user else None,
            "languages": [l.to_dict() for l in langs],
            "db_backend": db_backend(),
            "ai_configured": bool(app.config["GROQ_API_KEY"]),
            "ai_model": app.config["GROQ_MODEL"] if app.config["GROQ_API_KEY"] else None,
            "demo_enabled": app.config["DEMO_ENABLED"],
            "severity_points": SEVERITY_COST,
        })

    # --- Auth routes ---

    @app.get("/api/auth/me")
    def auth_me():
        user = current_user()
        return jsonify({"user": user.to_dict() if user else None})

    @app.post("/api/auth/register")
    def auth_register():
        data = get_json_body()
        full_name = str(data.get("full_name", "")).strip()
        email = str(data.get("email", "")).strip().lower()
        password = str(data.get("password", ""))

        if len(full_name) < 2 or len(full_name) > 80:
            return jsonify({"error": "Enter your name (2–80 characters)."}), 400
        if not EMAIL_RE.match(email):
            return jsonify({"error": "Enter a valid email address."}), 400
        if len(password) < 8:
            return jsonify({"error": "Password must be at least 8 characters long."}), 400
        if User.query.filter_by(email=email).first():
            return jsonify({"error": "An account with this email already exists."}), 409

        user = User(
            full_name=full_name,
            email=email,
            password_hash=generate_password_hash(password),
            is_demo=False,
        )
        db.session.add(user)
        db.session.commit()
        session.clear()
        session["user_id"] = user.id
        return jsonify({"user": user.to_dict()}), 201

    @app.post("/api/auth/login")
    def auth_login():
        data = get_json_body()
        email = str(data.get("email", "")).strip().lower()
        password = str(data.get("password", ""))
        user = User.query.filter_by(email=email).first()
        if not user or not check_password_hash(user.password_hash, password):
            return jsonify({"error": "Invalid email or password."}), 401
        session.clear()
        session["user_id"] = user.id
        return jsonify({"user": user.to_dict()})

    @app.post("/api/auth/demo")
    def auth_demo():
        if not app.config["DEMO_ENABLED"]:
            return jsonify({"error": "Demo account is disabled on this server."}), 403
        demo = User.query.filter_by(email=DEMO_EMAIL).first()
        if not demo:
            seed_database(create_demo=True)
            demo = User.query.filter_by(email=DEMO_EMAIL).first()
        if not demo:
            return jsonify({"error": "Demo account is unavailable."}), 500
        session.clear()
        session["user_id"] = demo.id
        return jsonify({"user": demo.to_dict()})

    @app.post("/api/auth/logout")
    def auth_logout():
        session.clear()
        return jsonify({"ok": True})

    # --- Analysis routes ---

    @app.post("/api/analyze")
    def api_analyze():
        data = get_json_body()
        code = data.get("code", "")
        lang_name = str(data.get("language", "Python")).strip()
        lang, err = validate_code_input(code, lang_name)
        if err:
            return jsonify({"error": err}), 400

        user = current_user()
        rules = get_rules_for_user(user, lang.id)
        result = analyze_code(code, lang.name, rules)

        save = bool(data.get("save", True))
        if user and save:
            title = str(data.get("title") or "").strip() or f"{lang.name} Check"
            snippet_id = data.get("snippet_id")
            if isinstance(snippet_id, str) and snippet_id.isdigit():
                snippet_id = int(snippet_id)
            elif not isinstance(snippet_id, int):
                snippet_id = None
            analysis = persist_analysis(user, lang, title, code, result, snippet_id=snippet_id, engine="static")
            payload = analysis.to_dict(include_code=False, include_findings=True)
            payload["saved"] = True
            payload["truncated"] = result["truncated"]
            return jsonify(payload)

        return jsonify({
            **result,
            "id": None,
            "saved": False,
            "language": lang.name,
            "ai_model": None,
            "ai_summary": None,
        })

    @app.post("/api/analyze-ai")
    @require_auth
    def api_analyze_ai(user: User):
        data = get_json_body()
        code = data.get("code", "")
        lang_name = str(data.get("language", "Python")).strip()
        lang, err = validate_code_input(code, lang_name)
        if err:
            return jsonify({"error": err}), 400

        rules = get_rules_for_user(user, lang.id)
        result = analyze_code(code, lang.name, rules)

        ai = analyze_with_groq(code, lang.name, app.config["GROQ_API_KEY"], app.config["GROQ_MODEL"])
        title = str(data.get("title") or "").strip() or f"{lang.name} AI Review"
        snippet_id = data.get("snippet_id") if isinstance(data.get("snippet_id"), int) else None

        if not ai["ok"]:
            # Still save the local static/AST run so the user never loses work.
            analysis = persist_analysis(user, lang, title, code, result, snippet_id=snippet_id, engine="static")
            payload = analysis.to_dict(include_code=False, include_findings=True)
            payload["saved"] = True
            payload["ai_error"] = ai["error"]
            payload["ai_code"] = ai.get("code")
            return jsonify(payload), 200

        combined = list(result["findings"]) + list(ai["findings"])
        combined.sort(key=lambda item: (item["line_number"], -SEVERITY_RANK.get(item["severity"], 0)))
        penalty = sum(item["penalty"] for item in combined)
        merged = {
            "findings": combined[:100],
            "score": max(0, 100 - penalty),
            "error_count": sum(1 for item in combined if item["severity"] == "error"),
            "warning_count": sum(1 for item in combined if item["severity"] == "warning"),
            "suggestion_count": sum(1 for item in combined if item["severity"] == "idea"),
        }

        analysis = persist_analysis(
            user,
            lang,
            title,
            code,
            merged,
            snippet_id=snippet_id,
            engine="hybrid",
            ai_model=ai["model"],
            ai_summary=ai["summary"],
        )
        payload = analysis.to_dict(include_code=False, include_findings=True)
        payload["saved"] = True
        payload["ai_issue_count"] = len(ai["findings"])
        return jsonify(payload)

    # --- Dashboard (CO5 Analytics) ---

    @app.get("/api/dashboard")
    @require_auth
    def api_dashboard(user: User):
        total_snippets = Snippet.query.filter_by(user_id=user.id).count()
        analyses = (
            Analysis.query.filter_by(user_id=user.id)
            .order_by(Analysis.analyzed_at.desc(), Analysis.id.desc())
            .all()
        )
        total_analyses = len(analyses)
        avg_score = round(sum(a.score for a in analyses) / total_analyses, 1) if total_analyses else None
        ai_analyses = sum(1 for a in analyses if a.engine == "hybrid")
        custom_rules = Rule.query.filter_by(user_id=user.id, is_builtin=False).count()

        finding_counts = dict(
            db.session.query(Finding.status, func.count(Finding.id))
            .join(Analysis, Finding.analysis_id == Analysis.id)
            .filter(Analysis.user_id == user.id)
            .group_by(Finding.status)
            .all()
        )

        # Group by language
        lang_stats: dict[str, dict] = {}
        for a in analyses:
            name = a.language.name if a.language else "Other"
            entry = lang_stats.setdefault(name, {"language": name, "runs": 0, "score_sum": 0, "issues": 0})
            entry["runs"] += 1
            entry["score_sum"] += a.score
            entry["issues"] += a.error_count + a.warning_count + a.suggestion_count
        by_language = [
            {
                "language": e["language"],
                "runs": e["runs"],
                "avg_score": round(e["score_sum"] / e["runs"], 1),
                "issues": e["issues"],
            }
            for e in sorted(lang_stats.values(), key=lambda x: x["runs"], reverse=True)
        ]

        # Top recurring finding titles
        top_rows = (
            db.session.query(Finding.title, Finding.severity, func.count(Finding.id).label("cnt"))
            .join(Analysis, Finding.analysis_id == Analysis.id)
            .filter(Analysis.user_id == user.id)
            .group_by(Finding.title, Finding.severity)
            .order_by(func.count(Finding.id).desc())
            .limit(6)
            .all()
        )
        top_issues = [{"title": r[0], "severity": r[1], "count": r[2]} for r in top_rows]

        trend = [
            {
                "id": a.id,
                "title": a.title,
                "language": a.language.name if a.language else "",
                "score": a.score,
                "engine": a.engine,
                "analyzed_at": a.analyzed_at.isoformat() if a.analyzed_at else None,
            }
            for a in reversed(analyses[:10])
        ]

        return jsonify({
            "total_snippets": total_snippets,
            "total_analyses": total_analyses,
            "avg_score": avg_score,
            "ai_analyses": ai_analyses,
            "custom_rules": custom_rules,
            "open_findings": finding_counts.get("open", 0),
            "resolved_findings": finding_counts.get("resolved", 0),
            "ignored_findings": finding_counts.get("ignored", 0),
            "by_severity": {
                "error": sum(a.error_count for a in analyses),
                "warning": sum(a.warning_count for a in analyses),
                "idea": sum(a.suggestion_count for a in analyses),
            },
            "by_language": by_language,
            "top_issues": top_issues,
            "score_trend": trend,
            "recent_analyses": [a.to_dict(include_code=False, include_findings=False) for a in analyses[:5]],
        })

    # --- Snippets CRUD ---

    @app.get("/api/snippets")
    @require_auth
    def list_snippets(user: User):
        q = request.args.get("q", "").strip().lower()
        lang_name = request.args.get("language", "").strip()
        category = request.args.get("category", "").strip()

        query = Snippet.query.filter_by(user_id=user.id)
        if lang_name:
            lang = Language.query.filter_by(name=lang_name).first()
            if lang:
                query = query.filter_by(language_id=lang.id)
        if category:
            query = query.filter_by(category=category)
        items = query.order_by(Snippet.updated_at.desc(), Snippet.id.desc()).all()
        if q:
            items = [
                s for s in items
                if q in s.title.lower() or q in s.description.lower() or q in s.category.lower() or q in s.source_code.lower()
            ]
        return jsonify({"snippets": [s.to_dict(include_code=False) for s in items]})

    @app.get("/api/snippets/<int:snippet_id>")
    @require_auth
    def get_snippet(user: User, snippet_id: int):
        snippet = Snippet.query.filter_by(id=snippet_id, user_id=user.id).first()
        if not snippet:
            return jsonify({"error": "Snippet not found."}), 404
        return jsonify({"snippet": snippet.to_dict(include_code=True)})

    @app.post("/api/snippets")
    @require_auth
    def create_snippet(user: User):
        data = get_json_body()
        title = str(data.get("title", "")).strip()
        category = str(data.get("category", "General")).strip()[:40] or "General"
        description = str(data.get("description", "")).strip()[:400]
        code = data.get("source_code", data.get("code", ""))
        lang_name = str(data.get("language", "Python")).strip()

        if len(title) < 2 or len(title) > 120:
            return jsonify({"error": "Enter a snippet title (2–120 characters)."}), 400
        lang, err = validate_code_input(code, lang_name)
        if err:
            return jsonify({"error": err}), 400

        snippet = Snippet(
            user_id=user.id,
            language_id=lang.id,
            title=title,
            category=category,
            description=description,
            source_code=code,
        )
        db.session.add(snippet)
        db.session.commit()
        return jsonify({"snippet": snippet.to_dict(include_code=True)}), 201

    @app.put("/api/snippets/<int:snippet_id>")
    @require_auth
    def update_snippet(user: User, snippet_id: int):
        snippet = Snippet.query.filter_by(id=snippet_id, user_id=user.id).first()
        if not snippet:
            return jsonify({"error": "Snippet not found."}), 404
        data = get_json_body()

        if "title" in data:
            title = str(data.get("title", "")).strip()
            if len(title) < 2 or len(title) > 120:
                return jsonify({"error": "Title must be 2–120 characters."}), 400
            snippet.title = title
        if "category" in data:
            snippet.category = str(data.get("category", "General")).strip()[:40] or "General"
        if "description" in data:
            snippet.description = str(data.get("description", "")).strip()[:400]
        if "language" in data or "source_code" in data or "code" in data:
            lang_name = str(data.get("language", snippet.language.name)).strip()
            code = data.get("source_code", data.get("code", snippet.source_code))
            lang, err = validate_code_input(code, lang_name)
            if err:
                return jsonify({"error": err}), 400
            snippet.language_id = lang.id
            snippet.source_code = code

        db.session.commit()
        return jsonify({"snippet": snippet.to_dict(include_code=True)})

    @app.delete("/api/snippets/<int:snippet_id>")
    @require_auth
    def delete_snippet(user: User, snippet_id: int):
        snippet = Snippet.query.filter_by(id=snippet_id, user_id=user.id).first()
        if not snippet:
            return jsonify({"error": "Snippet not found."}), 404
        db.session.delete(snippet)
        db.session.commit()
        return jsonify({"ok": True})

    # --- Analyses / History CRUD & Compare ---

    @app.get("/api/analyses")
    @require_auth
    def list_analyses(user: User):
        q = request.args.get("q", "").strip().lower()
        lang_name = request.args.get("language", "").strip()
        engine = request.args.get("engine", "").strip()

        query = Analysis.query.filter_by(user_id=user.id)
        if lang_name:
            lang = Language.query.filter_by(name=lang_name).first()
            if lang:
                query = query.filter_by(language_id=lang.id)
        if engine in {"static", "hybrid"}:
            query = query.filter_by(engine=engine)
        items = query.order_by(Analysis.analyzed_at.desc(), Analysis.id.desc()).limit(100).all()
        if q:
            items = [a for a in items if q in a.title.lower() or q in a.notes.lower() or q in a.source_code.lower()]
        return jsonify({"analyses": [a.to_dict(include_code=False, include_findings=False) for a in items]})

    @app.get("/api/analyses/compare")
    @require_auth
    def compare_analyses(user: User):
        left_id = request.args.get("left", type=int)
        right_id = request.args.get("right", type=int)
        if not left_id or not right_id or left_id == right_id:
            return jsonify({"error": "Select two different analyses to compare."}), 400
        left = Analysis.query.filter_by(id=left_id, user_id=user.id).first()
        right = Analysis.query.filter_by(id=right_id, user_id=user.id).first()
        if not left or not right:
            return jsonify({"error": "One or both analyses could not be found."}), 404

        diff_lines = list(
            difflib.unified_diff(
                left.source_code.splitlines(),
                right.source_code.splitlines(),
                fromfile=f"Run #{left.id} ({left.title})",
                tofile=f"Run #{right.id} ({right.title})",
                lineterm="",
                n=2,
            )
        )
        return jsonify({
            "left": left.to_dict(include_code=False, include_findings=True),
            "right": right.to_dict(include_code=False, include_findings=True),
            "score_delta": right.score - left.score,
            "issue_delta": (right.error_count + right.warning_count + right.suggestion_count)
            - (left.error_count + left.warning_count + left.suggestion_count),
            "diff": diff_lines[:250],
        })

    @app.get("/api/analyses/<int:analysis_id>")
    @require_auth
    def get_analysis(user: User, analysis_id: int):
        analysis = Analysis.query.filter_by(id=analysis_id, user_id=user.id).first()
        if not analysis:
            return jsonify({"error": "Analysis not found."}), 404
        return jsonify({"analysis": analysis.to_dict(include_code=True, include_findings=True)})

    @app.patch("/api/analyses/<int:analysis_id>")
    @require_auth
    def update_analysis(user: User, analysis_id: int):
        analysis = Analysis.query.filter_by(id=analysis_id, user_id=user.id).first()
        if not analysis:
            return jsonify({"error": "Analysis not found."}), 404
        data = get_json_body()
        if "title" in data:
            title = str(data.get("title", "")).strip()
            if len(title) < 2 or len(title) > 120:
                return jsonify({"error": "Title must be 2–120 characters."}), 400
            analysis.title = title
        if "notes" in data:
            analysis.notes = str(data.get("notes", "")).strip()[:600]
        db.session.commit()
        return jsonify({"analysis": analysis.to_dict(include_code=False, include_findings=False)})

    @app.delete("/api/analyses/<int:analysis_id>")
    @require_auth
    def delete_analysis(user: User, analysis_id: int):
        analysis = Analysis.query.filter_by(id=analysis_id, user_id=user.id).first()
        if not analysis:
            return jsonify({"error": "Analysis not found."}), 404
        db.session.delete(analysis)
        db.session.commit()
        return jsonify({"ok": True})

    @app.delete("/api/analyses")
    @require_auth
    def clear_analyses(user: User):
        Analysis.query.filter_by(user_id=user.id).delete()
        db.session.commit()
        return jsonify({"ok": True})

    # --- Finding status CRUD ---

    @app.patch("/api/findings/<int:finding_id>")
    @require_auth
    def update_finding(user: User, finding_id: int):
        finding = (
            Finding.query.join(Analysis, Finding.analysis_id == Analysis.id)
            .filter(Finding.id == finding_id, Analysis.user_id == user.id)
            .first()
        )
        if not finding:
            return jsonify({"error": "Finding not found."}), 404
        data = get_json_body()
        status = str(data.get("status", "")).strip().lower()
        if status not in VALID_STATUSES:
            return jsonify({"error": "Invalid status. Use open, resolved, or ignored."}), 400
        finding.status = status
        db.session.commit()
        return jsonify({"finding": finding.to_dict()})

    # --- Rules CRUD ---

    @app.get("/api/rules")
    def list_rules():
        user = current_user()
        lang_name = request.args.get("language", "").strip()
        scope = request.args.get("scope", "all").strip()

        if user:
            query = Rule.query.filter((Rule.is_builtin.is_(True)) | (Rule.user_id == user.id))
        else:
            query = Rule.query.filter(Rule.is_builtin.is_(True))

        if lang_name == "All Languages":
            query = query.filter(Rule.language_id.is_(None))
        elif lang_name:
            lang = Language.query.filter_by(name=lang_name).first()
            if lang:
                query = query.filter((Rule.language_id.is_(None)) | (Rule.language_id == lang.id))

        if scope == "builtin":
            query = query.filter(Rule.is_builtin.is_(True))
        elif scope == "custom":
            query = query.filter(Rule.is_builtin.is_(False))

        rules = query.order_by(Rule.is_builtin.asc(), Rule.language_id.asc(), Rule.title.asc()).all()
        return jsonify({"rules": [r.to_dict() for r in rules]})

    @app.post("/api/rules/test")
    def test_rule_pattern():
        data = get_json_body()
        pattern = str(data.get("pattern", ""))
        sample = str(data.get("sample", ""))[:4000]
        ok, err = validate_regex(pattern)
        if not ok:
            return jsonify({"ok": False, "error": err}), 400
        compiled = re.compile(pattern)
        matched_lines = [i + 1 for i, line in enumerate(sample.split("\n")) if compiled.search(line)]
        return jsonify({"ok": True, "matched_lines": matched_lines})

    @app.post("/api/rules")
    @require_auth
    def create_rule(user: User):
        data = get_json_body()
        title = str(data.get("title", "")).strip()
        lang_name = str(data.get("language", "All Languages")).strip()
        severity = str(data.get("severity", "warning")).strip().lower()
        pattern = str(data.get("pattern", "")).strip()
        message = str(data.get("message", "")).strip()

        if len(title) < 2 or len(title) > 100:
            return jsonify({"error": "Rule title must be 2–100 characters."}), 400
        if severity not in VALID_SEVERITIES:
            return jsonify({"error": "Severity must be error, warning, or idea."}), 400
        if len(message) < 5 or len(message) > 320:
            return jsonify({"error": "Message must be 5–320 characters."}), 400
        ok, err = validate_regex(pattern)
        if not ok:
            return jsonify({"error": err}), 400

        try:
            penalty = int(data.get("penalty_points", SEVERITY_COST[severity]))
        except (ValueError, TypeError):
            penalty = SEVERITY_COST[severity]
        penalty = max(0, min(50, penalty))

        language_id = None
        if lang_name and lang_name != "All Languages":
            lang = Language.query.filter_by(name=lang_name).first()
            if not lang:
                return jsonify({"error": "Invalid language selected."}), 400
            language_id = lang.id

        slug = re.sub(r"[^A-Z0-9]+", "_", title.upper()).strip("_")[:32] or "RULE"
        code = f"CUSTOM_{user.id}_{slug}_{secrets.token_hex(2).upper()}"

        rule = Rule(
            user_id=user.id,
            language_id=language_id,
            rule_code=code,
            title=title,
            severity=severity,
            engine="regex",
            pattern=pattern,
            message=message,
            penalty_points=penalty,
            is_active=True,
            is_builtin=False,
        )
        db.session.add(rule)
        db.session.commit()
        return jsonify({"rule": rule.to_dict()}), 201

    @app.put("/api/rules/<int:rule_id>")
    @require_auth
    def update_rule(user: User, rule_id: int):
        rule = Rule.query.filter_by(id=rule_id, user_id=user.id, is_builtin=False).first()
        if not rule:
            return jsonify({"error": "Custom rule not found."}), 404
        data = get_json_body()

        if "title" in data:
            title = str(data.get("title", "")).strip()
            if len(title) < 2 or len(title) > 100:
                return jsonify({"error": "Rule title must be 2–100 characters."}), 400
            rule.title = title
        if "severity" in data:
            sev = str(data.get("severity", "")).strip().lower()
            if sev not in VALID_SEVERITIES:
                return jsonify({"error": "Invalid severity."}), 400
            rule.severity = sev
        if "pattern" in data:
            pat = str(data.get("pattern", "")).strip()
            ok, err = validate_regex(pat)
            if not ok:
                return jsonify({"error": err}), 400
            rule.pattern = pat
        if "message" in data:
            msg = str(data.get("message", "")).strip()
            if len(msg) < 5 or len(msg) > 320:
                return jsonify({"error": "Message must be 5–320 characters."}), 400
            rule.message = msg
        if "penalty_points" in data:
            try:
                rule.penalty_points = max(0, min(50, int(data.get("penalty_points"))))
            except (ValueError, TypeError):
                return jsonify({"error": "Penalty points must be a number."}), 400
        if "language" in data:
            lang_name = str(data.get("language", "All Languages")).strip()
            if lang_name == "All Languages" or not lang_name:
                rule.language_id = None
            else:
                lang = Language.query.filter_by(name=lang_name).first()
                if not lang:
                    return jsonify({"error": "Invalid language."}), 400
                rule.language_id = lang.id
        if "is_active" in data:
            rule.is_active = bool(data.get("is_active"))

        db.session.commit()
        return jsonify({"rule": rule.to_dict()})

    @app.patch("/api/rules/<int:rule_id>/toggle")
    @require_auth
    def toggle_rule(user: User, rule_id: int):
        rule = Rule.query.filter_by(id=rule_id, user_id=user.id, is_builtin=False).first()
        if not rule:
            return jsonify({"error": "Custom rule not found."}), 404
        rule.is_active = not rule.is_active
        db.session.commit()
        return jsonify({"rule": rule.to_dict()})

    @app.delete("/api/rules/<int:rule_id>")
    @require_auth
    def delete_rule(user: User, rule_id: int):
        rule = Rule.query.filter_by(id=rule_id, user_id=user.id, is_builtin=False).first()
        if not rule:
            return jsonify({"error": "Custom rule not found."}), 404
        db.session.delete(rule)
        db.session.commit()
        return jsonify({"ok": True})

    @app.post("/api/rules/<int:rule_id>/clone")
    @require_auth
    def clone_rule(user: User, rule_id: int):
        source = Rule.query.filter_by(id=rule_id, is_builtin=True, engine="regex").first()
        if not source:
            return jsonify({"error": "Only built-in regex rules can be cloned."}), 404
        copy = Rule(
            user_id=user.id,
            language_id=source.language_id,
            rule_code=f"CUSTOM_{user.id}_{source.rule_code}_{secrets.token_hex(2).upper()}",
            title=f"{source.title} (Copy)",
            severity=source.severity,
            engine="regex",
            pattern=source.pattern,
            message=source.message,
            penalty_points=source.penalty_points,
            is_active=True,
            is_builtin=False,
        )
        db.session.add(copy)
        db.session.commit()
        return jsonify({"rule": copy.to_dict()}), 201

    return app


app = create_app()

if __name__ == "__main__":
    port = int(os.getenv("PORT", "5000"))
    debug = os.getenv("FLASK_DEBUG", "0") == "1"
    app.run(host="127.0.0.1", port=port, debug=debug)
