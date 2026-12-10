"""Export the ALP docs, README and changelog as a GitHub Wiki archive."""

import argparse
import os
import re
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import quote, unquote, urlsplit, urlunsplit
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parents[1]
REPOSITORY = "https://github.com/devsolux/alp"
WIKI = f"{REPOSITORY}/wiki"
WIKI_ASSETS = "https://raw.githubusercontent.com/wiki/devsolux/alp"
DOCS_SITE = "https://devsolux.github.io/alp"
# Repository files that become wiki pages, and their page names. The README is the
# wiki's Home, so the docs landing page (docs/index.md) becomes Overview.
REPOSITORY_PAGES = {"README.md": "Home", "CHANGELOG.md": "Changelog"}
# The sidebar lists these pages first, outside the sections.
TOP_PAGES = ("Home", "Overview", "Changelog")

FRONT_MATTER = re.compile(r"\A---\n(.*?)\n---\n", re.DOTALL)
HEADING = re.compile(r"^#{1,6} (.+?)\s*#*\s*$", re.MULTILINE)
FENCE = re.compile(r"^( *)(`{3,}|~{3,})(.*)$")
CALLOUT = re.compile(r' *(?:!!!|\?\?\?\+?) (\w+)(?: "((?:\\.|[^"])*)")?\s*$')
TAB = re.compile(r' *=== "(.+)"\s*$')
# Match code spans first so examples containing Markdown links remain literal.
INLINE = re.compile(
    r"(?P<code>(?P<ticks>`+)(?!`).+?(?<!`)(?P=ticks)(?!`))"
    r"|(?P<link>\]\((?P<url><[^>]+>|[^\s()]+)(?=[\s)]))"
    r'|(?P<attribute>\b(?:src|srcset)=")(?P<source>[^"\s]+)(?=")'
    r"|:(?:material|octicons)-[\w-]+:[ ]?"
    r"|\{\s*\.[^{}\n]+\}"
    r"|\+\+(?P<keys>[\w+]+)\+\+"
)


def fence_end(lines, start, marker):
    closing = re.compile(rf" *{marker[0]}{{{len(marker)},}}\s*$")
    for index in range(start + 1, len(lines)):
        if closing.fullmatch(lines[index]):
            return index
    raise ValueError(f"unclosed code fence: {lines[start]}")


def plain_blocks(lines, rewrite):
    """Flatten Material tabs and turn admonitions into Markdown quotes."""
    result = []
    index = 0
    while index < len(lines):
        line = lines[index]
        index += 1
        fence = FENCE.match(line)
        if fence:
            indent, marker, info = fence.groups()
            end = fence_end(lines, index - 1, marker)
            title = re.search(r'\btitle="([^"]+)"', info)
            if title:
                result.extend([f"{indent}*{title[1]}*", ""])
            language, *_ = info.split() or [""]
            result.extend([f"{indent}{marker}{language}", *lines[index : end + 1]])
            index = end + 1
            continue
        callout = CALLOUT.fullmatch(line)
        tab = TAB.fullmatch(line)
        if callout or tab:
            indent = len(line) - len(line.lstrip())
            prefix = " " * (indent + 4)
            body = []
            while index < len(lines) and (
                not lines[index].strip() or lines[index].startswith(prefix)
            ):
                body.append(lines[index][len(prefix) :])
                index += 1
            body = plain_blocks("\n".join(body).strip("\n").splitlines(), rewrite)
            padding = " " * indent
            if callout:
                kind, title = callout.groups()
                title = title.replace(r"\"", '"') if title else kind.capitalize()
                result.extend([f"{padding}> **{rewrite(title)}**", f"{padding}>"])
                result.extend(
                    f"{padding}> {part}" if part else f"{padding}>" for part in body
                )
            else:
                result.extend([f"{padding}**{rewrite(tab[1])}**", ""])
                result.extend(f"{padding}{part}" if part else "" for part in body)
            result.append("")
            continue
        if line.strip() in {
            '<div class="grid cards" markdown>',
            "</div>",
            '<p class="hero-tagline">',
            "</p>",
        }:
            continue
        if re.fullmatch(r"!\[.*\]\([^)]*#only-dark\)", line):
            line = "\n" + re.sub(r"^!\[[^]]*\]", "[Dark theme screenshot]", line)
        result.append(rewrite(line))
    return result


def wiki_name(path):
    parts = path.parts[:-1] if path.name == "index.md" else path.with_suffix("").parts
    return "-".join(parts).title() or "Overview"


def heading_anchors(markdown):
    """Map MkDocs fragments to the corresponding GitHub heading fragments."""
    anchors = {}
    mkdocs_counts = Counter()
    github_counts = Counter()
    lines = FRONT_MATTER.sub("", markdown, count=1).splitlines()
    index = 0
    while index < len(lines):
        line = lines[index]
        fence = FENCE.match(line)
        if fence:
            index = fence_end(lines, index, fence[2]) + 1
            continue
        index += 1
        match = HEADING.match(line)
        if not match:
            continue
        heading = match[1].replace("`", "").replace("*", "").lower()
        ascii_heading = unicodedata.normalize("NFKD", heading).encode("ascii", "ignore")
        words = re.sub(r"[^\w\s-]", "", ascii_heading.decode())
        original = re.sub(r"[-\s]+", "-", words).strip("-")
        github = re.sub(r"[^\w -]", "", heading).replace(" ", "-")
        mkdocs_count = mkdocs_counts[original]
        github_count = github_counts[github]
        mkdocs_counts[original] += 1
        github_counts[github] += 1
        original = f"{original}_{mkdocs_count}" if mkdocs_count else original
        github = f"{github}-{github_count}" if github_count else github
        anchors[original] = github
    return anchors


def export_wiki(root, destination):
    root = root.resolve()
    docs = root / "docs"
    pages = {
        path.relative_to(docs): path.read_text(encoding="utf-8")
        for path in sorted(docs.rglob("*.md"))
        if path.relative_to(docs).parts[0] not in {"assets", "includes", "overrides"}
    }
    if Path("index.md") not in pages:
        raise ValueError("docs/index.md is required for the wiki overview page")
    names = {path: wiki_name(path) for path in pages}
    # Keyed relative to docs/ like the guide pages, so their links resolve alike.
    for filename, name in REPOSITORY_PAGES.items():
        if not (root / filename).is_file():
            raise ValueError(f"{filename} is required for the wiki {name} page")
        path = Path("..", filename)
        pages[path] = (root / filename).read_text(encoding="utf-8")
        names[path] = name
    if len(set(names.values())) != len(names):
        raise ValueError("documentation paths produce duplicate wiki page names")
    anchors = {path: heading_anchors(markdown) for path, markdown in pages.items()}
    assets = set()

    def link(source, raw_url):
        url = urlsplit(raw_url.strip("<>"))
        if url.scheme or url.netloc:
            return raw_url
        resolved = (
            docs / source.parent / unquote(url.path) if url.path else docs / source
        ).resolve()
        target = (
            Path(os.path.relpath(resolved, docs))
            if resolved.is_relative_to(root)
            else None
        )
        fragment = unquote(url.fragment)
        if target in pages:
            if fragment:
                translated = anchors[target].get(fragment)
                if not translated:
                    raise ValueError(f"{source}: unknown heading in {raw_url}")
                fragment = translated
            address = f"{WIKI}/{names[target]}" if url.path else ""
        elif (
            target and target.parts[:1] == ("api-reference",) and target.suffix == ".md"
        ):
            module = root / "src" / Path(*target.parts[1:])
            if target.name == "index.md":
                module = module.with_name("__init__.py")
                target = target.parent
            else:
                module = module.with_suffix(".py")
                target = target.with_suffix("")
            # docs/gen_ref_pages.py publishes no page for a private module or package.
            private = any(part.startswith("_") for part in target.parts[1:])
            if private or not module.is_file():
                raise ValueError(f"{source}: unknown API reference {raw_url}")
            address = f"{DOCS_SITE}/{target.as_posix()}/"
        elif resolved.is_file() and target and target.parts[:1] == ("assets",):
            assets.add(target)
            address = f"{WIKI_ASSETS}/{quote(target.as_posix())}"
            if fragment in {"only-light", "only-dark"}:
                fragment = ""
        elif resolved.is_file() and resolved.is_relative_to(root):
            repo_path = resolved.relative_to(root).as_posix()
            address = f"{REPOSITORY}/blob/main/{quote(repo_path)}"
        else:
            raise ValueError(f"{source}: missing target {raw_url}")
        return urlunsplit((*urlsplit(address)[:3], url.query, quote(fragment)))

    def inline(source, match):
        if match["code"]:
            return match[0]
        if match["url"]:
            return f"]({link(source, match['url'])}"
        if match["source"]:
            return match["attribute"] + link(source, match["source"])
        if match["keys"]:
            return f"`{match['keys'].title()}`"
        return ""

    output = {}
    groups = defaultdict(list)
    for path, original in pages.items():
        name = names[path]
        markdown = FRONT_MATTER.sub("", original, count=1)
        lines = plain_blocks(
            markdown.splitlines(),
            lambda line: INLINE.sub(
                lambda match: inline(path, match),
                line,
            ),
        )
        output[f"{name}.md"] = "\n".join(lines).strip() + "\n"

        if name not in TOP_PAGES:
            metadata = FRONT_MATTER.match(original)
            title = (
                re.search(r"^title: (.+)$", metadata[1], re.MULTILINE)
                if metadata
                else None
            )
            title = title or HEADING.search(markdown)
            section = (
                path.parts[0].replace("-", " ").title()
                if len(path.parts) > 1
                else "ALP"
            )
            groups[section].append(f"- [{title[1] if title else name}]({WIKI}/{name})")

    sidebar = [
        f"**[Home]({WIKI}/Home)**",
        "",
        *(f"- [{name}]({WIKI}/{name})" for name in TOP_PAGES[1:]),
    ]
    sections = (
        "ALP",
        "Getting Started",
        "User Guide",
        "Tutorials",
        "Showcase",
        "Deployment",
    )
    for section in (*sections, *sorted(groups.keys() - set(sections))):
        if section in groups:
            sidebar.extend(
                [
                    "",
                    "<details>",
                    f"<summary>{section}</summary>",
                    "",
                    *groups[section],
                    "",
                    "</details>",
                ]
            )
    output["_Sidebar.md"] = "\n".join(sidebar) + "\n"

    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=destination.parent) as stage:
        temp = Path(stage) / destination.name
        with ZipFile(temp, "w", ZIP_DEFLATED) as archive:
            for filename, markdown in output.items():
                archive.writestr(filename, markdown)
            for asset in sorted(assets):
                archive.write(docs / asset, asset.as_posix())
        temp.replace(destination)
    return len(pages)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path, help="output ZIP file")
    args = parser.parse_args()
    try:
        count = export_wiki(ROOT, args.archive)
    except ValueError as exc:
        parser.exit(1, f"{exc}\n")
    print(f"Exported {count} wiki pages to {args.archive}")


if __name__ == "__main__":
    main()
