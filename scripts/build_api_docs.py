"""Generate a local, searchable reference from the actual runtime OpenAPI schema."""

import argparse
import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from workflow_studio_server.api import create_app  # noqa: E402
from workflow_studio_server.runtime import Studio  # noqa: E402
from workflow_studio_server.type_packs import check_or_exit  # noqa: E402

HTML = """<!doctype html>
<html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>Workflow Studio offline API reference</title><link rel="stylesheet" href="reference.css">
<main><p>Workflow Studio · synthetic and offline</p><h1>API reference</h1>
<p>Generated from the packaged runtime. Dynamic workflow payloads still require the
immutable release contract and runtime validation. This reference grants no permissions.</p>
<p><a href="../index.html#/api">Open Studio</a> · <a href="openapi.json">OpenAPI JSON</a>
· <a href="audit.json">Schema audit</a></p>
<label for="search">Find endpoints or schemas</label>
<input id="search" type="search" placeholder="Search method, path, field or schema">
<p id="count" role="status"></p><div id="results"></div></main>
<script src="reference.js"></script></html>
"""

# The page wears the Studio's colours, fonts and four type sizes. It does not follow the Studio's
# theme choice, so it is dark unless the operating system asks for light. The values are a copy
# of DESIGN.md's, so the image builds the page without it; the palette test keeps them equal.
PAGE_PALETTE = """/* DESIGN.md's palette and type as scripts/design_tokens.py page_tokens() renders them;
   studio_tests/test_generated_page_palette.py keeps this copy equal to it. */
:root {
  color-scheme: dark;
  --foreground: #f5f5f5;
  --muted: #b8b8b8;
  --focus: #6aa5ff;
  --background: #171717;
  --surface: #262626;
  --border: #2e2e2e;
  --input-border: #7a7a7a;
  --studio-font-sans:
    system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
  --studio-font-mono: "SFMono-Regular", Consolas, "Liberation Mono", monospace;
  --type-title-size: 1.25rem;
  --type-title-weight: 500;
  --type-title-leading: 1.2;
  --type-title-tracking: -0.01em;
  --type-section-size: 1rem;
  --type-section-weight: 500;
  --type-section-leading: 1.3;
  --type-section-tracking: 0em;
  --type-body-size: 0.875rem;
  --type-body-weight: 400;
  --type-body-leading: 1.45;
  --type-body-tracking: 0em;
  --type-meta-size: 0.75rem;
  --type-meta-weight: 400;
  --type-meta-leading: 1.35;
  --type-meta-tracking: 0em;
  --radius-control: 0.5rem;
}
@media (prefers-color-scheme: light) {
  :root {
    color-scheme: light;
    --foreground: #1f1f1f;
    --muted: #5e5e5e;
    --focus: #2a60bc;
    --background: #f5f5f5;
    --surface: #ffffff;
    --border: #e3e3e3;
    --input-border: #7d7d7d;
  }
}
@media (prefers-contrast: more) {
  :root {
    --border: #8a8a8a;
    --input-border: #9e9e9e;
  }
}
@media (prefers-contrast: more) and (prefers-color-scheme: light) {
  :root {
    --border: #757575;
    --input-border: #4d4d4d;
  }
}
"""
RULES = """*{box-sizing:border-box}
body{margin:0;color:var(--foreground);background:var(--background);
font-family:var(--studio-font-sans);font-size:var(--type-body-size);
line-height:var(--type-body-leading);font-optical-sizing:auto}
main{max-width:1080px;margin:auto;padding:32px 24px}
main>p:first-child{margin:0 0 4px;color:var(--muted);font-size:var(--type-meta-size);
line-height:var(--type-meta-leading)}
h1{margin:0 0 12px;font-size:var(--type-title-size);font-weight:var(--type-title-weight);
line-height:var(--type-title-leading);letter-spacing:var(--type-title-tracking)}
p{max-width:85ch}a{color:var(--focus)}
label{display:block;margin:24px 0 4px;font-weight:500}
input{width:100%;min-height:2rem;padding:4px 12px;color:var(--foreground);
background:var(--surface);border:1px solid var(--input-border);
border-radius:var(--radius-control);font:inherit}
input::placeholder{color:var(--muted);opacity:1}
input:focus-visible,summary:focus-visible,a:focus-visible{outline:2px solid var(--focus);
outline-offset:2px}
#count{color:var(--muted);font-size:var(--type-meta-size);line-height:var(--type-meta-leading)}
details{margin:8px 0;padding:12px 16px;border:1px solid var(--border);
border-radius:var(--radius-control);background:var(--surface)}
summary{cursor:pointer;font-weight:500;overflow-wrap:anywhere}
pre{margin:12px 0 0;white-space:pre-wrap;overflow-wrap:anywhere;
font-family:var(--studio-font-mono);font-size:var(--type-meta-size);
line-height:var(--type-meta-leading)}
@media(max-width:480px){main{padding:20px 16px}}
@media(prefers-contrast:more){input:focus-visible,summary:focus-visible,a:focus-visible{
outline-width:3px}}
@media(forced-colors:active){input,details{border-color:CanvasText}}
"""
CSS = PAGE_PALETTE + RULES


def documents() -> dict[str, str]:
    with TemporaryDirectory(prefix="workflow-studio-openapi-") as directory:
        studio = Studio(Path(directory) / "schema.sqlite")
        try:
            schema = create_app(studio).openapi()
        finally:
            studio.close()
    audit = schema.get(
        "x-workflow-studio-schema-audit", {"schema_version": 1, "status": "not_audited"}
    )
    records = []
    for path, methods in sorted(schema["paths"].items()):
        for method, operation in sorted(methods.items()):
            if method in {"get", "post", "put", "patch", "delete", "head", "options"}:
                records.append({"title": f"{method.upper()} {path}", "body": operation})
    for name, definition in sorted(schema.get("components", {}).get("schemas", {}).items()):
        records.append({"title": f"Schema · {name}", "body": definition})
    records.append({"title": "Schema completeness audit", "body": audit})
    # Bundled data makes the standalone reference work through file:// without fetch/CORS.
    script = "const records = " + json.dumps(records, ensure_ascii=True, sort_keys=True) + ";\n"
    script += """const search=document.querySelector('#search');
const results=document.querySelector('#results');const count=document.querySelector('#count');
function render(){const query=search.value.toLowerCase().trim();
const selected=records.filter(row=>JSON.stringify(row).toLowerCase().includes(query));
results.replaceChildren();for(const row of selected){const item=document.createElement('details');
const title=document.createElement('summary');title.textContent=row.title;
const body=document.createElement('pre');body.textContent=JSON.stringify(row.body,null,2);
item.append(title,body);results.append(item)}count.textContent=selected.length+' matching entries';}
search.addEventListener('input',render);render();
"""
    return {
        "index.html": HTML,
        "reference.css": CSS,
        "reference.js": script,
        "openapi.json": json.dumps(schema, indent=2, sort_keys=True) + "\n",
        "audit.json": json.dumps(audit, indent=2, sort_keys=True) + "\n",
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--check", action="store_true", help="Read-only schema/document drift check"
    )
    args = parser.parse_args()
    check_or_exit()
    generated = documents()
    if args.check:
        drift = [
            name
            for name, text in generated.items()
            if not (args.output / name).is_file() or (args.output / name).read_text() != text
        ]
        print(json.dumps({"schema_version": 1, "drift": drift, "files": len(generated)}))
        raise SystemExit(bool(drift))
    if args.output.exists() and (args.output.is_symlink() or any(args.output.iterdir())):
        parser.error("Choose a new or empty directory; existing documentation is preserved.")
    args.output.mkdir(parents=True, exist_ok=True)
    for name, text in generated.items():
        (args.output / name).write_text(text, encoding="utf-8")
    print(json.dumps({"files": sorted(generated), "output": str(args.output)}))


if __name__ == "__main__":
    main()
