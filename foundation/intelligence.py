import json


def detect_stack(documents):
    """Detect languages, frameworks, containers, and CI/CD tooling from indexed files."""
    docs = list(documents)
    paths = [doc.path for doc in docs]
    lower_paths = {p.lower(): doc.text for p, doc in zip(paths, docs, strict=True)}

    languages = set()
    frameworks = set()
    tooling = set()
    manifests = []
    workflows = []

    for path in paths:
        lp = path.lower()
        if lp.endswith(".py"):
            languages.add("Python")
        elif lp.endswith((".ts", ".tsx")):
            languages.add("TypeScript")
        elif lp.endswith((".js", ".jsx")):
            languages.add("JavaScript")
        elif lp.endswith(".go"):
            languages.add("Go")
        elif lp.endswith(".rs"):
            languages.add("Rust")
        elif lp.endswith(".java"):
            languages.add("Java")

        if lp.startswith(".github/workflows/") and lp.endswith((".yml", ".yaml")):
            workflows.append(path)
            tooling.add("GitHub Actions")

        name = lp.rsplit("/", 1)[-1]
        if name in {"package.json", "pyproject.toml", "requirements.txt", "go.mod", "cargo.toml", "pom.xml"}:
            manifests.append(path)
        if name == "dockerfile" or name.startswith("dockerfile."):
            manifests.append(path)
            tooling.add("Docker")
        if name in {"compose.yaml", "compose.yml", "docker-compose.yml", "docker-compose.yaml"}:
            manifests.append(path)
            tooling.add("Docker Compose")

    for lp, text in lower_paths.items():
        if lp.endswith("package.json"):
            try:
                pkg = json.loads(text)
                deps = {**(pkg.get("dependencies") or {}), **(pkg.get("devDependencies") or {})}
                if "next" in deps:
                    frameworks.add("Next.js")
                if "react" in deps:
                    frameworks.add("React")
                if "vite" in deps:
                    frameworks.add("Vite")
                if "express" in deps:
                    frameworks.add("Express")
            except ValueError:
                pass
        if lp.endswith(("requirements.txt", "pyproject.toml")):
            low_text = text.lower()
            if "fastapi" in low_text:
                frameworks.add("FastAPI")
            if "django" in low_text:
                frameworks.add("Django")
            if "flask" in low_text:
                frameworks.add("Flask")
            if "sqlalchemy" in low_text:
                tooling.add("SQLAlchemy")
            if "pytest" in low_text:
                tooling.add("Pytest")

    return {
        "indexed_files": len(paths),
        "languages": sorted(languages),
        "frameworks": sorted(frameworks),
        "tooling": sorted(tooling),
        "manifests": sorted(set(manifests)),
        "workflows": sorted(workflows),
    }


def suggest_ci_workflow(stack):
    """Generate a technology-specific GitHub Actions workflow from detected stack."""
    langs = set(stack.get("languages", []))
    lines = [
        "name: CI",
        "",
        "on:",
        "  push:",
        "  pull_request:",
        "",
        "permissions:",
        "  contents: read",
        "",
        "jobs:",
    ]
    if "Python" in langs:
        lines.extend([
            "  python-checks:",
            "    runs-on: ubuntu-latest",
            "    steps:",
            "      - uses: actions/checkout@v4",
            "      - uses: actions/setup-python@v5",
            "        with:",
            "          python-version: '3.12'",
            "      - run: python -m pip install --upgrade pip",
            "      - run: if [ -f requirements.txt ]; then pip install -r requirements.txt; fi",
            "      - run: pip install pytest ruff && ruff check . && pytest -q",
        ])
    if "TypeScript" in langs or "JavaScript" in langs:
        lines.extend([
            "  node-checks:",
            "    runs-on: ubuntu-latest",
            "    steps:",
            "      - uses: actions/checkout@v4",
            "      - uses: actions/setup-node@v4",
            "        with:",
            "          node-version: '22'",
            "      - run: npm ci",
            "      - run: npm run build",
        ])
    if "Python" not in langs and "TypeScript" not in langs and "JavaScript" not in langs:
        lines.extend([
            "  baseline:",
            "    runs-on: ubuntu-latest",
            "    steps:",
            "      - uses: actions/checkout@v4",
            "      - run: echo 'Configure language-specific build and test steps'",
        ])
    return "\n".join(lines) + "\n"
