# Code Doctor — System Design & Report Reference (BCA-OJT-519)

> Use these diagrams and notes on a **light/white background** when preparing your printed spiral-bound report. Remember: **Figure captions go at the BOTTOM**, and **Table captions go at the TOP**.

## 1. Software Stack & Justification

| Component | Technology | Reason for Selection |
|---|---|---|
| Backend | Python 3 + Flask | Clean micro-framework, built-in `ast` module for real Python syntax/structure analysis, easy to deploy and maintain. |
| ORM & Database | SQLAlchemy (`SQLite` local / `PostgreSQL` cloud) | Single schema works offline as `codedoctor.db` and switches to persistent cloud PostgreSQL via `DATABASE_URL` with no code changes. |
| Auth & Security | Werkzeug password hashing + `HttpOnly` sessions | Industry-standard salted password hashes; prevents client-side API key exposure. |
| Optional AI Engine | Groq REST API (server-side proxy) | Fast free-tier LLM review returning structured JSON with graceful fallback when offline or rate-limited. |
| Frontend | HTML5, CSS3, Vanilla JS | Lightweight, zero bundler complexity, fast loading, offline bundled fonts, high-contrast dark & light modes. |

## 2. Inputs & Outputs

- **Inputs:** User registration/login credentials, source code (typed, pasted, or uploaded `.py`/`.js`/`.java`/`.cpp`/`.html`/`.css` up to 100 KB / 5,000 lines), snippet metadata (title, category, description), custom regex rules (title, language, severity, penalty, pattern, message), analysis notes, and finding statuses (`open`/`resolved`/`ignored`).
- **Outputs:** Quality score (`0–100`), categorized diagnostics (`error`, `warning`, `idea`) with exact line numbers, rule/AST/AI source tags, optional Groq AI summary & fix suggestions, gutter severity markers, unified before/after diff comparison, Dashboard analytics (score trend, language averages, recurring issues), and printable white-background PDF/HTML reports.

## 3. Database Normalization (1NF → 2NF → 3NF)

1. **First Normal Form (1NF):** Every table stores atomic scalar values in each column. Findings are stored as individual rows in `findings` (not comma-separated lists inside `analyses`), and snippets store a single `category` value.
2. **Second Normal Form (2NF):** Every table uses a single-column surrogate primary key (`id`), eliminating partial dependencies on composite keys.
3. **Third Normal Form (3NF):** Non-key attributes depend strictly on their table's primary key — language metadata (`name`, `extension`, `sample_code`) lives only in `languages`, user credentials live only in `users`, and rule definitions live only in `rules`. *(Note: `score`, `error_count`, `warning_count`, and `suggestion_count` on `analyses` are immutable point-in-time run snapshots so historical reports remain accurate even if a user later edits or deletes a custom rule.)*

## 4. Entity-Relationship Diagram (ERD)

```mermaid
erDiagram
    USERS ||--o{ SNIPPETS : owns
    USERS ||--o{ ANALYSES : runs
    USERS ||--o{ RULES : creates
    LANGUAGES ||--o{ SNIPPETS : categorizes
    LANGUAGES ||--o{ ANALYSES : targets
    LANGUAGES ||--o{ RULES : scopes
    SNIPPETS ||--o{ ANALYSES : tracks
    ANALYSES ||--o{ FINDINGS : contains
    RULES ||--o{ FINDINGS : flags

    USERS {
        int id PK
        string full_name
        string email UK
        string password_hash
        bool is_demo
        datetime created_at
    }
    LANGUAGES {
        int id PK
        string name UK
        string extension
        string monogram
        text sample_code
    }
    SNIPPETS {
        int id PK
        int user_id FK
        int language_id FK
        string title
        string category
        string description
        text source_code
        datetime created_at
        datetime updated_at
    }
    RULES {
        int id PK
        int user_id FK
        int language_id FK
        string rule_code
        string title
        string severity
        string engine
        string pattern
        string message
        int penalty_points
        bool is_active
        bool is_builtin
    }
    ANALYSES {
        int id PK
        int user_id FK
        int snippet_id FK
        int language_id FK
        string title
        text source_code
        string engine
        string ai_model
        text ai_summary
        int score
        int error_count
        int warning_count
        int suggestion_count
        string notes
        datetime analyzed_at
    }
    FINDINGS {
        int id PK
        int analysis_id FK
        int rule_id FK
        string source
        string severity
        int line_number
        string title
        text message
        text suggestion
        string status
    }
```

## 5. Data Flow Diagrams

### Level 0 (Context Diagram)

```mermaid
flowchart LR
    U["Student / Reviewer"] -->|"Credentials, code, rules, filters"| S["Code Doctor System"]
    S -->|"Diagnostics, score, diffs, reports, analytics"| U
    S <-->|"Optional JSON review request / findings"| G["Groq AI API (HTTPS)"]
```

### Level 1 (Main Processes)

```mermaid
flowchart TD
    U["User"] --> P1["1.0 Auth & Session Manager"]
    P1 <--> D1[("D1: users")]

    U --> P2["2.0 Snippet Library CRUD"]
    P2 <--> D2[("D2: snippets / languages")]

    U --> P3["3.0 Rule Manager CRUD"]
    P3 <--> D3[("D3: rules")]

    U --> P4["4.0 Hybrid Code Analyzer"]
    D3 -->|"Active rules"| P4
    P4 <-->|"Optional AI Review"| G["Groq API"]
    P4 --> D4[("D4: analyses / findings")]

    P4 --> P5["5.0 History, Diff & Report Export"]
    D4 <--> P5
    P5 --> U

    D2 --> P6["6.0 Dashboard Analytics"]
    D4 --> P6
    P6 --> U
```

## 6. CO5 Evaluation Idea for Chapter 5 (Results & Discussions)

Run the same 10–15 test snippets across three configurations and tabulate results:
1. **Regex-only checks (Phase 1 baseline)** vs. **Python AST checks (Phase 2)** — measure false positives on commented/string examples (e.g., `# x == None`, `"debugger"`).
2. **Local Static/AST** vs. **Hybrid (Static/AST + Groq AI)** — compare response time, bugs detected, fix quality, and offline reliability.
