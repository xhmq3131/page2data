#!/usr/bin/env python3
"""
page2data - zero-dependency web page to structured data extractor.

Turns any HTML page into CSV / JSON rows using a small CSS-subset selector
engine. No bs4, no lxml, no requests. Python 3.9+ standard library only.

  python page2data.py https://example.com/list \
      --select "div.item" \
      --fields "title=h2|price=.price|link=a@href" \
      --out items.csv

Field syntax:  name=selector[@attr]
  * '=' or ':' may separate name and selector; '=' is preferred because
    selectors may contain ':' pseudo-classes.
  * The whole selector is used as the field name when no name is given.
  * @attr pulls an attribute instead of text (@text = text, @html = own text).

Selector grammar (deliberately small, predictable):
  tag                       match tag name
  .cls                      contains class
  #id                       id equals
  tag.cls / tag#id          tag AND class / id
  a b                       b is a descendant of a
  a > b                     b is a direct child of a
  a + b                     b is the next sibling of a
  *                         any tag
  :nth-child(n)             n-th child (1-based), also :first-child / :last-child

Author: page2data toolkit.
"""

from __future__ import annotations

import argparse
import csv
import gzip
import io
import json
import re
import sys
import time
import urllib.error
import urllib.request
import zlib
from html.parser import HTMLParser
from typing import Dict, Iterator, List, Optional, Sequence, Tuple, Union

__version__ = "1.1.0"

VOID_TAGS = {
    "area", "base", "br", "col", "embed", "hr", "img", "input",
    "link", "meta", "param", "source", "track", "wbr",
}

DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)

NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


# --------------------------------------------------------------------------
# DOM
# --------------------------------------------------------------------------

class Node:
    """A tolerant DOM node. Keeps text and children interleaved so that
    `<p>a<b>x</b>c</p>` yields "axc", not "acx"."""

    __slots__ = ("tag", "attrs", "children", "parent", "parts")

    def __init__(self, tag: str, attrs: Dict[str, str], parent: Optional["Node"] = None):
        self.tag = tag
        self.attrs = attrs
        self.children: List["Node"] = []
        self.parent = parent
        self.parts: List[Union[str, "Node"]] = []

    # -- text helpers ------------------------------------------------------
    def all_text(self) -> str:
        out: List[str] = []
        for p in self.parts:
            if isinstance(p, str):
                out.append(p)
            else:
                out.append(p.all_text())
        return "".join(out)

    def clean_text(self) -> str:
        return re.sub(r"\s+", " ", self.all_text()).strip()

    def own_text(self) -> str:
        return re.sub(r"\s+", " ", "".join(p for p in self.parts if isinstance(p, str))).strip()

    # -- tree helpers ------------------------------------------------------
    def all_children(self) -> List["Node"]:
        """Element children only (the ones nth-child counts)."""
        return self.children

    def index_in_parent(self) -> int:
        if self.parent is None:
            return -1
        return self.parent.children.index(self)

    def descendants(self) -> Iterator["Node"]:
        for ch in self.children:
            yield ch
            yield from ch.descendants()

    def matches(self, tag: Optional[str], classes: Sequence[str],
                node_id: Optional[str], pseudo: Optional[Tuple[str, int]]) -> bool:
        if tag and tag != "*" and self.tag != tag:
            return False
        if node_id is not None and self.attrs.get("id") != node_id:
            return False
        if classes:
            own = set((self.attrs.get("class") or "").split())
            for c in classes:
                if c not in own:
                    return False
        if pseudo is not None:
            kind, arg = pseudo
            parent = self.parent
            if parent is None:
                return False
            sibs = parent.children
            if not sibs:
                return False
            idx = sibs.index(self) + 1  # 1-based
            if kind == "nth-child" and idx != arg:
                return False
            if kind == "first-child" and idx != 1:
                return False
            if kind == "last-child" and idx != len(sibs):
                return False
        return True

    def __repr__(self) -> str:  # pragma: no cover - debug aid
        return f"<{self.tag} {self.attrs}>"


class DomBuilder(HTMLParser):
    """Builds a light DOM tree. Tolerant of unclosed tags, which is what real pages are."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = Node("#document", {})
        self.stack: List[Node] = [self.root]
        self.skip_depth = 0

    def _add(self, node: Node) -> None:
        parent = self.stack[-1]
        parent.children.append(node)
        parent.parts.append(node)
        node.parent = parent

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag in ("script", "style", "noscript"):
            self.skip_depth += 1
            return
        attr_map = {k.lower(): (v if v is not None else "") for k, v in attrs}
        node = Node(tag, attr_map)
        self._add(node)
        if tag not in VOID_TAGS:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        tag = tag.lower()
        attr_map = {k.lower(): (v if v is not None else "") for k, v in attrs}
        self._add(Node(tag, attr_map))

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in ("script", "style", "noscript"):
            self.skip_depth = max(0, self.skip_depth - 1)
            return
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i].tag == tag:
                del self.stack[i:]
                return

    def handle_data(self, data):
        if self.skip_depth:
            return
        if self.stack:
            self.stack[-1].parts.append(data)


def parse_html(html: str) -> Node:
    builder = DomBuilder()
    builder.feed(html)
    builder.close()
    return builder.root


# --------------------------------------------------------------------------
# Selector engine
# --------------------------------------------------------------------------

_PSEUDO_RE = re.compile(r":(nth-child|first-child|last-child)(?:\((\d+)\))?")


def _parse_simple(token: str):
    """Parse one compound selector like 'div.item#main:nth-child(2)'."""
    tag: Optional[str] = None
    classes: List[str] = []
    node_id: Optional[str] = None
    pseudo: Optional[Tuple[str, int]] = None

    m = re.match(r"^([a-zA-Z0-9*_-]+)", token)
    if m:
        tag = m.group(1).lower()
        token = token[m.end():]

    while token:
        ch = token[0]
        if ch == ".":
            m = re.match(r"^\.([^.#>\s:]+)", token)
            if not m:
                raise ValueError(f"bad class selector near {token!r}")
            classes.append(m.group(1))
            token = token[m.end():]
        elif ch == "#":
            m = re.match(r"^#([^.#>\s:]+)", token)
            if not m:
                raise ValueError(f"bad id selector near {token!r}")
            node_id = m.group(1)
            token = token[m.end():]
        elif ch == ":":
            m = _PSEUDO_RE.match(token)
            if not m:
                raise ValueError(
                    f"unsupported pseudo-class near {token!r} "
                    f"(supported: :nth-child(n), :first-child, :last-child)")
            kind = m.group(1)
            arg = int(m.group(2)) if m.group(2) else 1
            if kind == "nth-child" and m.group(2) is None:
                raise ValueError(":nth-child requires a number")
            pseudo = (kind, arg)
            token = token[m.end():]
        else:
            raise ValueError(f"unexpected char {ch!r} in selector")
    return tag, classes, node_id, pseudo


class Selector:
    """Compiled selector supporting descendant, child and adjacent-sibling combinators."""

    __slots__ = ("raw", "steps")

    def __init__(self, raw: str):
        self.raw = raw.strip()
        if not self.raw:
            raise ValueError("empty selector")
        parts: List[Tuple[str, str]] = []
        buf = ""
        pending_comb: Optional[str] = None
        depth = 0
        for ch in self.raw:
            if ch == "(":
                depth += 1
                buf += ch
            elif ch == ")":
                depth = max(0, depth - 1)
                buf += ch
            elif depth == 0 and ch in ">+":
                if buf.strip():
                    parts.append((pending_comb or " ", buf.strip()))
                    buf = ""
                pending_comb = ch
            elif depth == 0 and ch.isspace():
                if buf.strip():
                    parts.append((pending_comb or " ", buf.strip()))
                    buf = ""
                    pending_comb = None
            else:
                buf += ch
        if buf.strip():
            parts.append((pending_comb or " ", buf.strip()))
        if not parts:
            raise ValueError(f"could not parse selector {raw!r}")

        self.steps: List[Tuple[str, tuple]] = []
        for idx, (comb, tok) in enumerate(parts):
            self.steps.append((comb if idx else "", _parse_simple(tok)))

    def _match_from(self, node: Node, idx: int) -> bool:
        comb, step = self.steps[idx]
        if not node.matches(*step):
            return False
        if idx == 0:
            return True
        prev_comb = comb
        if prev_comb == ">":
            parent = node.parent
            return bool(parent and parent.tag != "#document" and self._match_from(parent, idx - 1))
        if prev_comb == "+":
            parent = node.parent
            if not parent:
                return False
            i = parent.children.index(node)
            return i > 0 and self._match_from(parent.children[i - 1], idx - 1)
        cur = node.parent
        while cur is not None and cur.tag != "#document":
            if self._match_from(cur, idx - 1):
                return True
            cur = cur.parent
        return False

    def matches(self, node: Node) -> bool:
        return self._match_from(node, len(self.steps) - 1)

    def select(self, root: Node) -> List[Node]:
        return [n for n in root.descendants() if self.matches(n)]


# --------------------------------------------------------------------------
# Fetching
# --------------------------------------------------------------------------

def fetch(url: str, timeout: float = 20.0, ua: str = DEFAULT_UA,
          headers: Optional[Dict[str, str]] = None, retries: int = 2) -> str:
    hdrs = {
        "User-Agent": ua,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9,zh-CN;q=0.8",
        "Accept-Encoding": "gzip, deflate",
    }
    if headers:
        hdrs.update(headers)
    last: Optional[Exception] = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers=hdrs)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
                enc = (resp.headers.get("Content-Encoding") or "").lower()
                if enc == "gzip":
                    raw = gzip.decompress(raw)
                elif enc == "deflate":
                    try:
                        raw = zlib.decompress(raw)
                    except zlib.error:
                        raw = zlib.decompress(raw, -zlib.MAX_WBITS)
                charset = resp.headers.get_content_charset() or "utf-8"
                try:
                    return raw.decode(charset, errors="replace")
                except LookupError:
                    return raw.decode("utf-8", errors="replace")
        except urllib.error.HTTPError as e:
            last = e
            if e.code in (429, 503) and attempt < retries:
                time.sleep(2.0 * (attempt + 1))
                continue
            raise
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            last = e
            if attempt < retries:
                time.sleep(1.5 * (attempt + 1))
                continue
            raise
    raise RuntimeError(f"fetch failed: {last}")


# --------------------------------------------------------------------------
# Field spec + extraction
# --------------------------------------------------------------------------

def parse_fields(spec: str) -> List[Tuple[str, Selector, Optional[str]]]:
    out: List[Tuple[str, Selector, Optional[str]]] = []
    for chunk in spec.split("|"):
        chunk = chunk.strip()
        if not chunk:
            continue
        attr: Optional[str] = None
        # split trailing @attr, but not a @ inside a pseudo-class
        if "@" in chunk:
            head, _, attr = chunk.rpartition("@")
            if attr and re.match(r"^[A-Za-z_:-]+$", attr):
                chunk = head
            else:
                attr = None

        name: Optional[str] = None
        sel = chunk
        if "=" in chunk:
            head, _, tail = chunk.partition("=")
            if NAME_RE.match(head.strip()):
                name, sel = head.strip(), tail
        elif ":" in chunk:
            head, _, tail = chunk.partition(":")
            if NAME_RE.match(head.strip()) and tail.strip():
                name, sel = head.strip(), tail
        if name is None:
            name = sel.strip()
        out.append((name, Selector(sel.strip()), attr))
    if not out:
        raise ValueError("no fields parsed from --fields")
    return out


def extract_rows(root: Node, container: Selector,
                 fields: List[Tuple[str, Selector, Optional[str]]]) -> List[Dict[str, str]]:
    rows: List[Dict[str, str]] = []
    for box in container.select(root):
        row: Dict[str, str] = {}
        for name, sel, attr in fields:
            hits = sel.select(box)
            if not hits:
                row[name] = ""
                continue
            node = hits[0]
            if attr is None or attr == "text":
                row[name] = node.clean_text()
            elif attr == "html":
                row[name] = node.own_text()
            else:
                row[name] = node.attrs.get(attr, "")
        rows.append(row)
    return rows


def dedupe(rows: List[Dict[str, str]]) -> List[Dict[str, str]]:
    seen = set()
    out = []
    for r in rows:
        key = tuple(sorted(r.items()))
        if key in seen:
            continue
        seen.add(key)
        out.append(r)
    return out


# --------------------------------------------------------------------------
# Output
# --------------------------------------------------------------------------

def write_csv(rows: List[Dict[str, str]], path: str) -> None:
    if not rows:
        with open(path, "w", newline="", encoding="utf-8") as f:
            f.write("")
        return
    cols = list(rows[0].keys())
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def write_json(rows: List[Dict[str, str]], path: str) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(rows, f, ensure_ascii=False, indent=2)


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="page2data",
        description="Extract structured rows from any HTML page, zero dependencies.",
    )
    p.add_argument("url", help="page URL to fetch, or '-' to read HTML from stdin")
    p.add_argument("--select", required=True,
                   help='container selector, e.g. "div.item" or "table#list tr"')
    p.add_argument("--fields", required=True,
                   help='field spec, e.g. "title=h2|price=.price|url=a@href"')
    p.add_argument("--out", help="output file (.csv / .json); default prints to stdout")
    p.add_argument("--format", choices=["csv", "json"], default=None,
                   help="output format; inferred from --out extension otherwise")
    p.add_argument("--timeout", type=float, default=20.0)
    p.add_argument("--ua", default=DEFAULT_UA, help="override User-Agent")
    p.add_argument("--header", action="append", default=[],
                   metavar="K:V", help="extra request header, repeatable")
    p.add_argument("--dedupe", action="store_true", help="drop duplicate rows")
    p.add_argument("--limit", type=int, default=0, help="max rows, 0 = unlimited")
    p.add_argument("--dump-selectors", action="store_true",
                   help="print how many nodes each part of --select matches (debugging)")
    p.add_argument("--version", action="version", version=f"page2data {__version__}")
    return p


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)

    headers = {}
    for h in args.header:
        if ":" not in h:
            print(f"bad --header {h!r}, expected K:V", file=sys.stderr)
            return 2
        k, _, v = h.partition(":")
        headers[k.strip()] = v.strip()

    if args.url == "-":
        html = sys.stdin.read()
    else:
        try:
            html = fetch(args.url, timeout=args.timeout, ua=args.ua, headers=headers or None)
        except Exception as e:
            print(f"fetch error: {e}", file=sys.stderr)
            return 1

    root = parse_html(html)

    try:
        container = Selector(args.select)
        fields = parse_fields(args.fields)
    except ValueError as e:
        print(f"selector error: {e}", file=sys.stderr)
        return 2

    if args.dump_selectors:
        print(f"container matches: {len(container.select(root))}", file=sys.stderr)
        for name, sel, attr in fields:
            print(f"  {name}: {len(sel.select(root))} nodes{' @' + attr if attr else ''}",
                  file=sys.stderr)

    rows = extract_rows(root, container, fields)
    if args.dedupe:
        rows = dedupe(rows)
    if args.limit and len(rows) > args.limit:
        rows = rows[: args.limit]

    fmt = args.format
    if fmt is None:
        fmt = "json" if (args.out and args.out.lower().endswith(".json")) else "csv"

    if args.out:
        if fmt == "json":
            write_json(rows, args.out)
        else:
            write_csv(rows, args.out)
        print(f"{len(rows)} rows -> {args.out}", file=sys.stderr)
    else:
        if fmt == "json":
            print(json.dumps(rows, ensure_ascii=False, indent=2))
        else:
            buf = io.StringIO()
            if rows:
                w = csv.DictWriter(buf, fieldnames=list(rows[0].keys()), extrasaction="ignore")
                w.writeheader()
                w.writerows(rows)
            sys.stdout.write(buf.getvalue())

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
