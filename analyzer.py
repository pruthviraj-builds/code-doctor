"""Hybrid code analyzer: DB regex rules, Python AST inspection, and optional Groq AI."""

from __future__ import annotations

import ast
import json
import re
from typing import Iterable

import requests

SEVERITY_COST = {"error": 15, "warning": 5, "idea": 2}
SEVERITY_RANK = {"error": 3, "warning": 2, "idea": 1}
VALID_SEVERITIES = {"error", "warning", "idea"}
MAX_LINE_LENGTH_FOR_REGEX = 2000
MAX_FINDINGS = 100

# Reject common nested-quantifier patterns that can cause catastrophic backtracking.
_UNSAFE_QUANTIFIER_RE = re.compile(r"\((?:[^()\\]|\\.)*[+*](?:[^()\\]|\\.)*\)[+*?{]")


def validate_regex(pattern: str) -> tuple[bool, str]:
    """Validate a user-supplied regex rule pattern safely."""
    pattern = (pattern or "").strip()
    if not pattern:
        return False, "Pattern cannot be empty."
    if len(pattern) > 240:
        return False, "Pattern must be 240 characters or fewer."
    if _UNSAFE_QUANTIFIER_RE.search(pattern):
        return False, "Pattern contains nested quantifiers and may be unsafe."
    try:
        re.compile(pattern)
    except re.error as exc:
        return False, f"Invalid regular expression: {exc}"
    return True, ""


def _make_finding(
    *,
    line: int,
    severity: str,
    title: str,
    message: str,
    source: str,
    rule_id: int | None = None,
    rule_code: str | None = None,
    suggestion: str | None = None,
    penalty: int | None = None,
) -> dict:
    sev = severity if severity in VALID_SEVERITIES else "warning"
    cost = SEVERITY_COST[sev] if penalty is None else max(0, min(50, int(penalty)))
    return {
        "rule_id": rule_id,
        "rule_code": rule_code,
        "source": source,
        "severity": sev,
        "line": max(1, int(line)),
        "line_number": max(1, int(line)),
        "title": title[:120],
        "message": message[:600],
        "suggestion": suggestion[:400] if suggestion else None,
        "penalty": cost,
        "status": "open",
    }


def _collect_loaded_names(node: ast.AST) -> set[str]:
    names: set[str] = set()
    for child in ast.walk(node):
        if isinstance(child, ast.Name) and isinstance(child.ctx, (ast.Load, ast.Del)):
            names.add(child.id)
    return names


def _has_len_guard(func_node: ast.FunctionDef | ast.AsyncFunctionDef, var_name: str, call_line: int) -> bool:
    """Check whether a function checks if var_name is non-empty before call_line."""
    for child in ast.walk(func_node):
        if isinstance(child, ast.If) and getattr(child, "lineno", 0) <= call_line:
            src_names = {n.id for n in ast.walk(child.test) if isinstance(n, ast.Name)}
            if var_name in src_names:
                return True
        if isinstance(child, ast.IfExp) and getattr(child, "lineno", 0) == call_line:
            src_names = {n.id for n in ast.walk(child.test) if isinstance(n, ast.Name)}
            if var_name in src_names:
                return True
    return False


def _check_unreachable(body: list[ast.stmt], emit) -> None:
    """Warn on statements after return/raise/break/continue inside a block."""
    terminal_hit = False
    for stmt in body:
        if terminal_hit:
            emit(
                "PY_AST_UNREACHABLE",
                stmt.lineno,
                "warning",
                "Unreachable code",
                "This statement sits after a return, raise, break, or continue and will never run.",
                "Remove the unreachable statement or move it above the exiting statement.",
            )
            break
        if isinstance(stmt, (ast.Return, ast.Raise, ast.Break, ast.Continue)):
            terminal_hit = True
        for attr in ("body", "orelse", "finalbody"):
            nested = getattr(stmt, attr, None)
            if isinstance(nested, list) and nested:
                _check_unreachable(nested, emit)
        if isinstance(stmt, ast.Try):
            for handler in stmt.handlers:
                _check_unreachable(handler.body, emit)


def analyze_python_ast(code: str, ast_rule_map: dict[str, object]) -> list[dict]:
    """Run real structural checks on Python source using stdlib ast."""
    findings: list[dict] = []

    def emit(code_key: str, line: int, default_sev: str, title: str, message: str, suggestion: str | None = None):
        rule = ast_rule_map.get(code_key)
        if rule is not None and not rule.is_active:
            return
        findings.append(
            _make_finding(
                line=line,
                severity=rule.severity if rule else default_sev,
                title=rule.title if rule else title,
                message=message,
                source="ast",
                rule_id=rule.id if rule else None,
                rule_code=code_key,
                suggestion=suggestion,
                penalty=rule.penalty_points if rule else SEVERITY_COST[default_sev],
            )
        )

    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        line_no = exc.lineno or 1
        detail = exc.msg or "Invalid Python syntax."
        emit(
            "PY_AST_SYNTAX",
            line_no,
            "error",
            "Syntax error",
            f"Python parser error: {detail}.",
            "Check indentation, colons, parentheses, and quotation marks around this line.",
        )
        return findings

    _check_unreachable(tree.body, emit)

    for node in ast.walk(tree):
        # Bare except: catches SystemExit and KeyboardInterrupt as well.
        if isinstance(node, ast.ExceptHandler) and node.type is None:
            emit(
                "PY_AST_BARE_EXCEPT",
                node.lineno,
                "warning",
                "Bare except handler",
                "Catching every exception with bare 'except:' can hide bugs and interrupt signals.",
                "Catch a specific exception, e.g. 'except ValueError as err:'.",
            )

        # Wildcard import: from x import *
        if isinstance(node, ast.ImportFrom) and any(alias.name == "*" for alias in node.names):
            emit(
                "PY_AST_WILDCARD_IMPORT",
                node.lineno,
                "idea",
                "Wildcard import",
                f"Wildcard import from '{node.module or ''}' pollutes the namespace.",
                "Import only the specific names you need.",
            )

        # Comparison to None / True / False using == or !=
        if isinstance(node, ast.Compare):
            for op, comp in zip(node.ops, node.comparators):
                if isinstance(op, (ast.Eq, ast.NotEq)) and isinstance(comp, ast.Constant):
                    if comp.value is None:
                        kw = "is" if isinstance(op, ast.Eq) else "is not"
                        emit(
                            "PY_AST_COMPARE_NONE",
                            node.lineno,
                            "idea",
                            "Use identity check for None",
                            f"Use '{kw} None' instead of '{'==' if kw == 'is' else '!='} None'.",
                            f"Replace the comparison with '{kw} None' (PEP 8).",
                        )

        # Dangerous eval() / exec() calls
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in {"eval", "exec"}:
            emit(
                "PY_AST_DANGEROUS_EVAL",
                node.lineno,
                "warning",
                f"Use of {node.func.id}()",
                f"Calling {node.func.id}() can execute arbitrary code if input is untrusted.",
                "Prefer ast.literal_eval() for data literals or explicit parsing.",
            )

        # Duplicate constant keys inside dict literals
        if isinstance(node, ast.Dict):
            seen_keys: dict[object, int] = {}
            for key in node.keys:
                if isinstance(key, ast.Constant):
                    typed_key = (type(key.value), key.value)
                    if typed_key in seen_keys:
                        emit(
                            "PY_AST_DUPLICATE_KEY",
                            key.lineno,
                            "warning",
                            "Duplicate dictionary key",
                            f"Key {key.value!r} overwrites an earlier entry on line {seen_keys[typed_key]}.",
                            "Remove or rename the duplicate key.",
                        )
                    else:
                        seen_keys[typed_key] = key.lineno

        # Function-level checks
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            # Mutable defaults
            defaults = list(node.args.defaults) + [d for d in node.args.kw_defaults if d is not None]
            for default in defaults:
                if isinstance(default, (ast.List, ast.Dict, ast.Set)):
                    emit(
                        "PY_AST_MUTABLE_DEFAULT",
                        default.lineno,
                        "warning",
                        "Mutable default argument",
                        f"Function '{node.name}' uses a mutable default literal that is shared across calls.",
                        "Default to None and create a fresh list/dict/set inside the function body.",
                    )

            # Long function
            end_line = getattr(node, "end_lineno", node.lineno) or node.lineno
            if end_line - node.lineno > 50:
                emit(
                    "PY_AST_LONG_FUNCTION",
                    node.lineno,
                    "idea",
                    "Long function",
                    f"Function '{node.name}' spans {end_line - node.lineno + 1} lines.",
                    "Split large functions into smaller focused helpers.",
                )

            # Division by len(x) without empty check inside function
            for child in ast.walk(node):
                if isinstance(child, ast.BinOp) and isinstance(child.op, (ast.Div, ast.FloorDiv, ast.Mod)):
                    right = child.right
                    if (
                        isinstance(right, ast.Call)
                        and isinstance(right.func, ast.Name)
                        and right.func.id == "len"
                        and len(right.args) == 1
                        and isinstance(right.args[0], ast.Name)
                    ):
                        target = right.args[0].id
                        if not _has_len_guard(node, target, child.lineno):
                            emit(
                                "PY_AST_UNSAFE_LEN_DIV",
                                child.lineno,
                                "warning",
                                "Potential division by zero",
                                f"If '{target}' is empty, len({target}) is zero. Handle the empty case before dividing.",
                                f"Add 'if not {target}: return 0' (or raise/handle appropriately) before dividing.",
                            )

            # Unused local variables (skip names starting with '_' and nested scope loads handled conservatively)
            loaded = _collect_loaded_names(node)
            assigned_once: dict[str, int] = {}
            for stmt in node.body:
                for target_node in ast.walk(stmt):
                    if isinstance(target_node, ast.Assign):
                        for t in target_node.targets:
                            if isinstance(t, ast.Name) and not t.id.startswith("_"):
                                assigned_once.setdefault(t.id, target_node.lineno)
            for name, lineno in assigned_once.items():
                if name not in loaded:
                    emit(
                        "PY_AST_UNUSED_VAR",
                        lineno,
                        "idea",
                        "Unused local variable",
                        f"Variable '{name}' is assigned in '{node.name}' but never read.",
                        f"Use '{name}', remove it, or prefix with '_' if intentionally unused.",
                    )

    return findings


def analyze_code(code: str, language_name: str, rules: Iterable[object]) -> dict:
    """Run hybrid static analysis (Python AST + active DB regex rules)."""
    lines = code.split("\n")
    rule_list = list(rules)
    ast_rules = {r.rule_code: r for r in rule_list if getattr(r, "engine", "regex") == "ast"}
    regex_rules = [r for r in rule_list if getattr(r, "engine", "regex") == "regex" and r.is_active]

    findings: list[dict] = []

    if language_name == "Python":
        findings.extend(analyze_python_ast(code, ast_rules))

    # Compile regex rules once per run.
    compiled_rules = []
    for rule in regex_rules:
        ok, _ = validate_regex(rule.pattern)
        if not ok:
            continue
        flags = re.IGNORECASE if rule.rule_code.endswith("_CI") or rule.rule_code == "GEN_TODO" else 0
        compiled_rules.append((rule, re.compile(rule.pattern, flags)))

    existing_keys = {(f["line"], f["rule_code"]) for f in findings if f["rule_code"]}

    for idx, raw in enumerate(lines):
        if len(raw) > MAX_LINE_LENGTH_FOR_REGEX:
            line_num = idx + 1
            findings.append(
                _make_finding(
                    line=line_num,
                    severity="idea",
                    title="Very long line",
                    message="Line exceeds 2,000 characters and was skipped by regex rules.",
                    source="static",
                )
            )
            continue

        line_num = idx + 1
        for rule, compiled in compiled_rules:
            if (line_num, rule.rule_code) in existing_keys:
                continue
            target = raw if rule.rule_code == "GEN_TRAILING_SPACE" else raw.strip()
            if not target and rule.rule_code != "GEN_TRAILING_SPACE":
                continue
            if compiled.search(target):
                findings.append(
                    _make_finding(
                        line=line_num,
                        severity=rule.severity,
                        title=rule.title,
                        message=rule.message,
                        source="static",
                        rule_id=rule.id,
                        rule_code=rule.rule_code,
                        penalty=rule.penalty_points,
                    )
                )
                existing_keys.add((line_num, rule.rule_code))

    findings.sort(key=lambda item: (item["line"], -SEVERITY_RANK.get(item["severity"], 0)))

    total_penalty = sum(item["penalty"] for item in findings)
    score = max(0, 100 - total_penalty)
    error_count = sum(1 for item in findings if item["severity"] == "error")
    warning_count = sum(1 for item in findings if item["severity"] == "warning")
    suggestion_count = sum(1 for item in findings if item["severity"] == "idea")

    return {
        "engine": "static",
        "score": score,
        "error_count": error_count,
        "warning_count": warning_count,
        "suggestion_count": suggestion_count,
        "total_findings": len(findings),
        "truncated": len(findings) > MAX_FINDINGS,
        "findings": findings[:MAX_FINDINGS],
    }


def _extract_json_object(text: str) -> dict | None:
    text = (text or "").strip()
    if not text:
        return None
    try:
        parsed = json.loads(text)
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        pass
    fence = re.search(r"```(?:json)?\s*(\{[\s\S]*\})\s*```", text)
    if fence:
        try:
            parsed = json.loads(fence.group(1))
            return parsed if isinstance(parsed, dict) else None
        except json.JSONDecodeError:
            pass
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        try:
            parsed = json.loads(text[start : end + 1])
            return parsed if isinstance(parsed, dict) else None
        except json.JSONDecodeError:
            return None
    return None


def analyze_with_groq(code: str, language_name: str, api_key: str, model: str) -> dict:
    """Call Groq's OpenAI-compatible Chat Completions endpoint for structured AI code review."""
    if not api_key:
        return {
            "ok": False,
            "error": "GROQ_API_KEY is not configured on the server. Add it to your .env file to enable AI Review.",
            "code": "missing_key",
        }

    lines = code.split("\n")
    line_count = len(lines)
    numbered_code = "\n".join(f"{i + 1}: {line}" for i, line in enumerate(lines))
    # Keep prompt token usage safe for free-tier limits.
    if len(numbered_code) > 24000:
        numbered_code = numbered_code[:24000] + "\n... (truncated for AI token limit)"

    system_prompt = (
        "You are a concise, accurate senior code reviewer. Analyze the provided numbered source code "
        "for real bugs, edge cases, security risks, and meaningful quality improvements. "
        "Ignore trivial formatting nitpicks unless impactful. "
        "Respond ONLY with valid JSON matching this exact schema:\n"
        '{"summary":"1-2 sentence overall assessment","issues":['
        '{"line":1,"severity":"error|warning|idea","title":"Short title",'
        '"message":"Clear explanation","suggestion":"Brief fix suggestion"}]}'
    )

    payload = {
        "model": model,
        "temperature": 0.15,
        "max_tokens": 1100,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": f"Language: {language_name}\n\n{numbered_code}"},
        ],
    }

    try:
        resp = requests.post(
            "https://api.groq.com/openai/v1/chat/completions",
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            json=payload,
            timeout=25,
        )
    except requests.Timeout:
        return {"ok": False, "error": "Groq AI request timed out. Local static results are still saved.", "code": "timeout"}
    except requests.RequestException:
        return {"ok": False, "error": "Could not reach Groq API (check internet connection).", "code": "network"}

    if resp.status_code == 401:
        return {"ok": False, "error": "Groq API rejected the key (HTTP 401). Verify GROQ_API_KEY in .env.", "code": "auth"}
    if resp.status_code == 429:
        return {"ok": False, "error": "Groq free-tier rate limit reached (HTTP 429). Wait a moment and retry.", "code": "rate_limit"}
    if resp.status_code >= 400:
        detail = ""
        try:
            err_body = resp.json().get("error", {})
            detail = f" ({err_body.get('message', '')[:120]})" if isinstance(err_body, dict) else ""
        except ValueError:
            pass
        return {"ok": False, "error": f"Groq API returned HTTP {resp.status_code}{detail}.", "code": "upstream"}

    try:
        content = resp.json()["choices"][0]["message"]["content"]
    except (KeyError, IndexError, ValueError, TypeError):
        return {"ok": False, "error": "Unexpected response format from Groq API.", "code": "bad_response"}

    parsed = _extract_json_object(content)
    if not parsed:
        return {"ok": False, "error": "AI returned non-JSON output. Try running AI Review again.", "code": "parse_error"}

    summary = str(parsed.get("summary") or "").strip()[:500]
    raw_issues = parsed.get("issues") if isinstance(parsed.get("issues"), list) else []

    ai_findings: list[dict] = []
    for item in raw_issues[:12]:
        if not isinstance(item, dict):
            continue
        try:
            line_num = int(item.get("line", 1))
        except (ValueError, TypeError):
            line_num = 1
        line_num = max(1, min(line_count, line_num))
        sev = str(item.get("severity", "idea")).strip().lower()
        if sev not in VALID_SEVERITIES:
            sev = "suggestion"
        if sev == "suggestion":
            sev = "idea"
        title = str(item.get("title") or "AI Observation").strip()[:120]
        message = str(item.get("message") or "").strip()[:500]
        suggestion = str(item.get("suggestion") or "").strip()[:400] or None
        if not message:
            continue
        ai_findings.append(
            _make_finding(
                line=line_num,
                severity=sev,
                title=title,
                message=message,
                source="ai",
                suggestion=suggestion,
                penalty=SEVERITY_COST[sev],
            )
        )

    return {"ok": True, "model": model, "summary": summary, "findings": ai_findings}
