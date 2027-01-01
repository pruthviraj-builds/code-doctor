"""Normalized 3NF SQLAlchemy ORM models for Code Doctor."""

from datetime import datetime, timezone
from flask_sqlalchemy import SQLAlchemy

db = SQLAlchemy()


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class User(db.Model):
    __tablename__ = "users"

    id = db.Column(db.Integer, primary_key=True)
    full_name = db.Column(db.String(80), nullable=False)
    email = db.Column(db.String(120), unique=True, nullable=False, index=True)
    password_hash = db.Column(db.String(255), nullable=False)
    is_demo = db.Column(db.Boolean, nullable=False, default=False)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)

    snippets = db.relationship("Snippet", back_populates="user", cascade="all, delete-orphan")
    analyses = db.relationship("Analysis", back_populates="user", cascade="all, delete-orphan")
    rules = db.relationship("Rule", back_populates="user", cascade="all, delete-orphan")

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "full_name": self.full_name,
            "email": self.email,
            "is_demo": self.is_demo,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }


class Language(db.Model):
    __tablename__ = "languages"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(32), unique=True, nullable=False)
    extension = db.Column(db.String(12), nullable=False)
    monogram = db.Column(db.String(6), nullable=False)
    sample_code = db.Column(db.Text, nullable=False)

    snippets = db.relationship("Snippet", back_populates="language")
    rules = db.relationship("Rule", back_populates="language")
    analyses = db.relationship("Analysis", back_populates="language")

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "extension": self.extension,
            "monogram": self.monogram,
            "sample_code": self.sample_code,
        }


class Snippet(db.Model):
    __tablename__ = "snippets"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    language_id = db.Column(db.Integer, db.ForeignKey("languages.id"), nullable=False, index=True)
    title = db.Column(db.String(120), nullable=False)
    category = db.Column(db.String(40), nullable=False, default="General")
    description = db.Column(db.String(400), nullable=False, default="")
    source_code = db.Column(db.Text, nullable=False)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)

    user = db.relationship("User", back_populates="snippets")
    language = db.relationship("Language", back_populates="snippets")
    analyses = db.relationship("Analysis", back_populates="snippet")

    def to_dict(self, include_code: bool = True) -> dict:
        data = {
            "id": self.id,
            "user_id": self.user_id,
            "language_id": self.language_id,
            "language": self.language.name if self.language else "",
            "title": self.title,
            "category": self.category,
            "description": self.description,
            "line_count": self.source_code.count("\n") + 1 if self.source_code else 0,
            "char_count": len(self.source_code or ""),
            "analysis_count": len(self.analyses),
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }
        if include_code:
            data["source_code"] = self.source_code
        return data


class Rule(db.Model):
    __tablename__ = "rules"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=True, index=True)
    language_id = db.Column(db.Integer, db.ForeignKey("languages.id"), nullable=True, index=True)
    rule_code = db.Column(db.String(64), nullable=False, index=True)
    title = db.Column(db.String(100), nullable=False)
    severity = db.Column(db.String(16), nullable=False, default="warning")  # error | warning | idea
    engine = db.Column(db.String(16), nullable=False, default="regex")  # regex | ast
    pattern = db.Column(db.String(260), nullable=False, default="")
    message = db.Column(db.String(320), nullable=False)
    penalty_points = db.Column(db.Integer, nullable=False, default=5)
    is_active = db.Column(db.Boolean, nullable=False, default=True)
    is_builtin = db.Column(db.Boolean, nullable=False, default=False)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)

    user = db.relationship("User", back_populates="rules")
    language = db.relationship("Language", back_populates="rules")
    findings = db.relationship("Finding", back_populates="rule")

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "user_id": self.user_id,
            "language_id": self.language_id,
            "language": self.language.name if self.language else "All Languages",
            "rule_code": self.rule_code,
            "title": self.title,
            "severity": self.severity,
            "engine": self.engine,
            "pattern": self.pattern,
            "message": self.message,
            "penalty_points": self.penalty_points,
            "is_active": self.is_active,
            "is_builtin": self.is_builtin,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }


class Analysis(db.Model):
    __tablename__ = "analyses"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    snippet_id = db.Column(db.Integer, db.ForeignKey("snippets.id", ondelete="SET NULL"), nullable=True, index=True)
    language_id = db.Column(db.Integer, db.ForeignKey("languages.id"), nullable=False, index=True)
    title = db.Column(db.String(120), nullable=False, default="Untitled Check")
    source_code = db.Column(db.Text, nullable=False)
    engine = db.Column(db.String(16), nullable=False, default="static")  # static | hybrid
    ai_model = db.Column(db.String(80), nullable=True)
    ai_summary = db.Column(db.Text, nullable=True)
    score = db.Column(db.Integer, nullable=False, default=100)
    error_count = db.Column(db.Integer, nullable=False, default=0)
    warning_count = db.Column(db.Integer, nullable=False, default=0)
    suggestion_count = db.Column(db.Integer, nullable=False, default=0)
    notes = db.Column(db.String(600), nullable=False, default="")
    analyzed_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow, index=True)

    user = db.relationship("User", back_populates="analyses")
    snippet = db.relationship("Snippet", back_populates="analyses")
    language = db.relationship("Language", back_populates="analyses")
    findings = db.relationship(
        "Finding",
        back_populates="analysis",
        cascade="all, delete-orphan",
        order_by="Finding.line_number.asc(), Finding.id.asc()",
    )

    def to_dict(self, include_code: bool = True, include_findings: bool = True) -> dict:
        data = {
            "id": self.id,
            "user_id": self.user_id,
            "snippet_id": self.snippet_id,
            "language_id": self.language_id,
            "language": self.language.name if self.language else "",
            "title": self.title,
            "engine": self.engine,
            "ai_model": self.ai_model,
            "ai_summary": self.ai_summary,
            "score": self.score,
            "error_count": self.error_count,
            "warning_count": self.warning_count,
            "suggestion_count": self.suggestion_count,
            "total_findings": self.error_count + self.warning_count + self.suggestion_count,
            "notes": self.notes,
            "analyzed_at": self.analyzed_at.isoformat() if self.analyzed_at else None,
        }
        if include_code:
            data["source_code"] = self.source_code
        if include_findings:
            data["findings"] = [f.to_dict() for f in self.findings]
        return data


class Finding(db.Model):
    __tablename__ = "findings"

    id = db.Column(db.Integer, primary_key=True)
    analysis_id = db.Column(db.Integer, db.ForeignKey("analyses.id", ondelete="CASCADE"), nullable=False, index=True)
    rule_id = db.Column(db.Integer, db.ForeignKey("rules.id", ondelete="SET NULL"), nullable=True, index=True)
    source = db.Column(db.String(16), nullable=False, default="static")  # static | ast | ai
    severity = db.Column(db.String(16), nullable=False, default="warning")  # error | warning | idea
    line_number = db.Column(db.Integer, nullable=False, default=1)
    title = db.Column(db.String(120), nullable=False, default="Issue")
    message = db.Column(db.Text, nullable=False)
    suggestion = db.Column(db.Text, nullable=True)
    status = db.Column(db.String(16), nullable=False, default="open")  # open | resolved | ignored
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)

    analysis = db.relationship("Analysis", back_populates="findings")
    rule = db.relationship("Rule", back_populates="findings")

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "analysis_id": self.analysis_id,
            "rule_id": self.rule_id,
            "rule_code": self.rule.rule_code if self.rule else None,
            "source": self.source,
            "severity": self.severity,
            "line": self.line_number,
            "line_number": self.line_number,
            "title": self.title,
            "message": self.message,
            "suggestion": self.suggestion,
            "status": self.status,
        }
