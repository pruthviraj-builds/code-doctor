"""Idempotent database seed for languages, built-in rules, and optional demo data."""

from datetime import datetime, timedelta, timezone

from sqlalchemy.exc import IntegrityError
from werkzeug.security import generate_password_hash

from analyzer import analyze_code
from models import Analysis, Finding, Language, Rule, Snippet, User, db

DEMO_EMAIL = "demo@codedoctor.local"
DEMO_PASSWORD = "DemoUser#2026"

LANGUAGES = [
    {
        "name": "Python",
        "extension": ".py",
        "monogram": "Py",
        "sample_code": """# Find the class average
def average(scores):
    total = sum(scores)
    return total / len(scores)

scores = [85, 92, 78, 90, 88]
result = average(scores)

if result >= 80:
    print("Great work!")

print("Average:", result)""",
    },
    {
        "name": "JavaScript",
        "extension": ".js",
        "monogram": "JS",
        "sample_code": """// Calculate a shopping total
function cartTotal(prices) {
  var total = 0;
  for (const price of prices) {
    total += price;
  }
  debugger;
  return total;
}

console.log(cartTotal([12, 8, 24]));""",
    },
    {
        "name": "Java",
        "extension": ".java",
        "monogram": "J",
        "sample_code": """public class Welcome {
    public static void main(String[] args) {
        String name = "Sam";
        if (name == "Sam") {
            System.out.println("Welcome!");
        }
    }
}""",
    },
    {
        "name": "C++",
        "extension": ".cpp",
        "monogram": "C+",
        "sample_code": """#include <iostream>
using namespace std;

int main() {
    int scores[] = {85, 92, 78};
    for (int score : scores) {
        cout << score << endl;
    }
    return 0;
}""",
    },
    {
        "name": "HTML",
        "extension": ".html",
        "monogram": "<>",
        "sample_code": """<!doctype html>
<html lang="en">
  <head><title>My gallery</title></head>
  <body>
    <h1>Travel photos</h1>
    <img src="mountain.jpg">
  </body>
</html>""",
    },
    {
        "name": "CSS",
        "extension": ".css",
        "monogram": "#",
        "sample_code": """/* A card for the home page */
.card {
    color: #1e293b;
    padding: 16px !important;
    border-radius: 8px;
}

.card:hover {
    background: #eff6ff;
}""",
    },
]

# (language_name_or_None, rule_code, title, severity, engine, pattern, message, penalty_points)
BUILTIN_RULES = [
    # Global hygiene rules
    (None, "GEN_LONG_LINE", "Line too long", "idea", "regex", r"^.{101,}$", "Split this long line (over 100 chars) to make it easier to read.", 2),
    (None, "GEN_TRAILING_SPACE", "Trailing whitespace", "idea", "regex", r"[ \t]+$", "Remove the trailing whitespace at the end of this line.", 2),
    (None, "GEN_TODO", "Unfinished task comment", "warning", "regex", r"^(#|//|/\*|<!--)\s*(TODO|FIXME)\b", "Review this unfinished TODO/FIXME comment before submitting.", 5),
    # Python AST checks
    ("Python", "PY_AST_SYNTAX", "Python syntax error", "error", "ast", "AST: SyntaxError", "Fix the Python syntax error detected by the parser.", 15),
    ("Python", "PY_AST_BARE_EXCEPT", "Bare except handler", "warning", "ast", "AST: ExceptHandler(type=None)", "Catch a specific exception so unexpected errors remain visible.", 5),
    ("Python", "PY_AST_MUTABLE_DEFAULT", "Mutable default argument", "warning", "ast", "AST: FunctionDef default list/dict/set", "Use None as the default and create a fresh collection inside the function.", 5),
    ("Python", "PY_AST_UNSAFE_LEN_DIV", "Unguarded len() division", "warning", "ast", "AST: BinOp(Div, len(x))", "Handle the empty collection case before dividing by len().", 5),
    ("Python", "PY_AST_COMPARE_NONE", "Identity check for None", "idea", "ast", "AST: Compare Eq/NotEq None", "Use 'is None' or 'is not None' instead of equality operators.", 2),
    ("Python", "PY_AST_WILDCARD_IMPORT", "Wildcard import", "idea", "ast", "AST: ImportFrom('*')", "Import only the names you need explicitly.", 2),
    ("Python", "PY_AST_DANGEROUS_EVAL", "Dynamic code execution", "warning", "ast", "AST: Call(eval|exec)", "Avoid eval()/exec() on untrusted input.", 5),
    ("Python", "PY_AST_DUPLICATE_KEY", "Duplicate dictionary key", "warning", "ast", "AST: Dict duplicate constant key", "Remove or rename duplicate dictionary keys.", 5),
    ("Python", "PY_AST_UNREACHABLE", "Unreachable statement", "warning", "ast", "AST: Statement after return/raise/break", "Remove code that can never execute.", 5),
    ("Python", "PY_AST_UNUSED_VAR", "Unused local variable", "idea", "ast", "AST: Assigned Name never loaded", "Remove unused local variables or prefix them with '_'.", 2),
    ("Python", "PY_AST_LONG_FUNCTION", "Long function (>50 lines)", "idea", "ast", "AST: FunctionDef span > 50", "Break large functions into smaller focused helpers.", 2),
    # JavaScript rules
    ("JavaScript", "JS_DEBUGGER", "Debugger statement", "warning", "regex", r"^debugger\b", "Remove this debugging breakpoint before release.", 5),
    ("JavaScript", "JS_VAR", "Legacy var declaration", "idea", "regex", r"^var\s+", "Use let for a reassigned variable or const for a fixed binding.", 2),
    ("JavaScript", "JS_LOOSE_EQ", "Loose equality check", "warning", "regex", r"^(if|while)\s*\(.*[^=!]([=!]=)[^=]", "Review this comparison. Use === or !== to avoid type coercion.", 5),
    ("JavaScript", "JS_ALERT", "Blocking alert() call", "idea", "regex", r"\balert\s*\(", "Avoid blocking alert() dialogs in production UI code.", 2),
    # Java rules
    ("Java", "JAVA_STR_EQ", "String reference comparison", "warning", "regex", r'(?:==|!=)\s*"', "Use .equals() to compare String contents instead of references.", 5),
    ("Java", "JAVA_EMPTY_CATCH", "Empty catch block", "warning", "regex", r"catch\s*\([^)]*\)\s*\{\s*\}", "Do not swallow exceptions silently inside an empty catch block.", 5),
    # C++ rules
    ("C++", "CPP_NAMESPACE_STD", "Global namespace import", "idea", "regex", r"^using namespace std\s*;", "Prefer explicit std:: names to avoid name collisions.", 2),
    ("C++", "CPP_GETS", "Unsafe gets() function", "error", "regex", r"\bgets\s*\(", "gets() is unsafe and removed from modern C++. Use std::getline instead.", 15),
    # HTML rules
    ("HTML", "HTML_IMG_ALT", "Image missing alt text", "warning", "regex", r"<img(?![^>]*\balt\s*=)[^>]*>", 'Give this image descriptive alt text, or alt="" for decoration.', 5),
    ("HTML", "HTML_TARGET_BLANK", "External link tabnabbing", "idea", "regex", r'target\s*=\s*"_blank"(?![^>]*rel\s*=)', 'Add rel="noopener noreferrer" alongside target="_blank".', 2),
    # CSS rules
    ("CSS", "CSS_IMPORTANT", "Avoid !important override", "idea", "regex", r"!important\b", "Check whether a more precise selector can replace !important.", 2),
]


def seed_database(create_demo: bool = True) -> None:
    """Populate languages, built-in rules, and an optional demo user idempotently."""
    lang_by_name: dict[str, Language] = {}
    for spec in LANGUAGES:
        lang = Language.query.filter_by(name=spec["name"]).first()
        if not lang:
            try:
                lang = Language(**spec)
                db.session.add(lang)
                db.session.commit()
            except IntegrityError:
                db.session.rollback()
                lang = Language.query.filter_by(name=spec["name"]).first()
        if lang:
            lang_by_name[lang.name] = lang

    for lang_name, code, title, sev, engine, pattern, msg, penalty in BUILTIN_RULES:
        exists = Rule.query.filter_by(rule_code=code, is_builtin=True).first()
        if not exists:
            try:
                db.session.add(
                    Rule(
                        user_id=None,
                        language_id=lang_by_name[lang_name].id if lang_name else None,
                        rule_code=code,
                        title=title,
                        severity=sev,
                        engine=engine,
                        pattern=pattern,
                        message=msg,
                        penalty_points=penalty,
                        is_active=True,
                        is_builtin=True,
                    )
                )
                db.session.commit()
            except IntegrityError:
                db.session.rollback()

    if not create_demo:
        return

    demo = User.query.filter_by(email=DEMO_EMAIL).first()
    if demo:
        return

    try:
        demo = User(
            full_name="Demo Reviewer",
            email=DEMO_EMAIL,
            password_hash=generate_password_hash(DEMO_PASSWORD),
            is_demo=True,
        )
        db.session.add(demo)
        db.session.flush()
    except IntegrityError:
        db.session.rollback()
        return

    # One sample custom rule so the Rules CRUD screen looks realistic immediately.
    custom_rule = Rule(
        user_id=demo.id,
        language_id=lang_by_name["JavaScript"].id,
        rule_code="CUSTOM_CONSOLE_LOG",
        title="Debug console.log left in",
        severity="idea",
        engine="regex",
        pattern=r"\bconsole\.log\s*\(",
        message="Remove temporary console.log statements before shipping.",
        penalty_points=2,
        is_active=True,
        is_builtin=False,
    )
    db.session.add(custom_rule)
    db.session.flush()

    demo_snippets = [
        (
            "Class Average Calculator",
            "Python",
            "Assignment",
            "Original version before adding empty-list guard.",
            """# Find the class average
def average(scores):
    total = sum(scores)
    return total / len(scores)

scores = [85, 92, 78, 90, 88]
print("Average:", average(scores))""",
            6,
        ),
        (
            "Class Average (Fixed)",
            "Python",
            "Assignment",
            "Added empty-list check to avoid ZeroDivisionError.",
            """# Find the class average safely
def average(scores):
    if not scores:
        return 0
    total = sum(scores)
    return total / len(scores)

scores = [85, 92, 78, 90, 88]
print("Average:", average(scores))""",
            4,
        ),
        (
            "Shopping Cart Total",
            "JavaScript",
            "Practice",
            "Contains var, debugger, and console.log for testing.",
            LANGUAGES[1]["sample_code"],
            3,
        ),
        (
            "Welcome String Check",
            "Java",
            "Lab",
            "Uses == instead of .equals() for String comparison.",
            LANGUAGES[2]["sample_code"],
            2,
        ),
        (
            "Gallery Markup",
            "HTML",
            "Web UI",
            "Image element missing alt attribute.",
            LANGUAGES[4]["sample_code"],
            1,
        ),
    ]

    all_rules_for_demo = Rule.query.filter(
        (Rule.is_builtin.is_(True)) | (Rule.user_id == demo.id)
    ).all()
    now = datetime.now(timezone.utc)

    for title, lang_name, category, desc, code, days_ago in demo_snippets:
        lang = lang_by_name[lang_name]
        snippet = Snippet(
            user_id=demo.id,
            language_id=lang.id,
            title=title,
            category=category,
            description=desc,
            source_code=code,
            created_at=now - timedelta(days=days_ago),
            updated_at=now - timedelta(days=days_ago),
        )
        db.session.add(snippet)
        db.session.flush()

        applicable = [r for r in all_rules_for_demo if r.language_id is None or r.language_id == lang.id]
        result = analyze_code(code, lang_name, applicable)

        analysis = Analysis(
            user_id=demo.id,
            snippet_id=snippet.id,
            language_id=lang.id,
            title=title,
            source_code=code,
            engine="static",
            score=result["score"],
            error_count=result["error_count"],
            warning_count=result["warning_count"],
            suggestion_count=result["suggestion_count"],
            notes="Seeded example analysis for demo walkthrough.",
            analyzed_at=now - timedelta(days=days_ago),
        )
        db.session.add(analysis)
        db.session.flush()

        for f in result["findings"]:
            db.session.add(
                Finding(
                    analysis_id=analysis.id,
                    rule_id=f["rule_id"],
                    source=f["source"],
                    severity=f["severity"],
                    line_number=f["line_number"],
                    title=f["title"],
                    message=f["message"],
                    suggestion=f["suggestion"],
                    status="open",
                )
            )

    db.session.commit()
