# page2data

**Turn any web page into clean CSV or JSON — one Python file, zero dependencies.**

`page2data.py` is a single-file web scraper that uses only the Python standard library.
No `requests`, no `BeautifulSoup`, no `lxml`, no virtualenv. If the machine has Python 3.8+,
it can scrape.

It exists for the boxes where you *cannot* `pip install`: locked CI runners, air-gapped
analysis machines, corporate images with a pinned package index, embedded devices, Windows
servers where building lxml means hunting wheels.

```bash
python page2data.py "https://news.ycombinator.com/" \
  --select "tr.athing" \
  --fields "rank=span.rank|title=span.titleline a|url=span.titleline a@href|site=span.sitestr" \
  --limit 3 --format json
```

```json
[
  {"rank": "1", "title": "Show HN: ...", "url": "https://...", "site": "example.com"},
  ...
]
```

---

## Free vs Toolkit

| | Free (this repo) | [Toolkit — $19](https://xhmq3131.github.io/page2data/) |
|---|---|---|
| CSS selector engine (12 features) | ✅ | ✅ |
| Field spec with `@attr`, `@text`, `@html` | ✅ | ✅ |
| CSV / JSON output, stdin input | ✅ | ✅ |
| gzip, charset sniffing, retry/backoff | ✅ | ✅ |
| **Pagination** (follow next-page links, dedupe, stop when gone) | — | ✅ |
| **Batch mode** (URL file, N workers, per-URL failure isolation) | — | ✅ |
| **Cookie jar** (Netscape format, login session reuse) | — | ✅ |
| **30 built-in recipes** (`--recipe hn`, `table`, `prices`, `jsonld`, …) | — | ✅ |
| License | MIT | Commercial, per developer |
| All 2.x updates | — | ✅ |

The free version is a complete, working scraper. The Toolkit adds the three things that
every *real* scraping job eventually needs: many pages, many URLs, and a login.

Buy it here: **https://xhmq3131.github.io/page2data/**

---

## Install

There is nothing to install.

```bash
git clone https://github.com/xhmq3131/page2data
cd page2data
python page2data.py --help
```

Requires Python 3.8+. Tested on 3.11 across Linux, macOS and Windows.

---

## Quick start

**1. A table**

```bash
python page2data.py "https://www.w3schools.com/html/html_tables.asp" \
  --select "table#customers tr" \
  --fields "a=td:nth-child(1)|b=td:nth-child(2)|c=td:nth-child(3)" \
  --limit 4
```

```
a,b,c
Alfreds Futterkiste,Maria Anders,Germany
Centro comercial Moctezuma,Francisco Chang,Mexico
Ernst Handel,Roland Mendel,Austria
```

**2. Links with their hrefs**

```bash
python page2data.py "https://news.ycombinator.com/" \
  --select "a" --fields "text=@text|href=@href" --limit 10
```

**3. Read from stdin**

```bash
curl -s https://example.com | python page2data.py - --select "p" --fields "text=@text"
```

**4. Dump the structure first, when you don't know the selectors**

```bash
python page2data.py "https://example.com/" --dump-selectors | head -40
```

---

## Selector syntax

One syntax, no jQuery, no XPath.

| Selector | Matches |
|---|---|
| `div` | any `<div>` |
| `.card` | class `card` |
| `#main` | id `main` |
| `[data-id]` / `[itemprop=price]` | attribute present / equals |
| `div p` | `<p>` anywhere inside a `<div>` |
| `div > p` | `<p>` whose direct parent is a `<div>` |
| `h2 + p` | `<p>` immediately after an `<h2>` |
| `*` | any element |
| `li:first-child` / `li:last-child` | positional |
| `tr:nth-child(2)` | nth child |
| `h2, h3` | either (comma group) |

## Field syntax

```
name=selector|name2=selector2|name3=selector3@attr
```

- `|` separates fields
- `=` or `:` separates the column name from the selector
- `@attr` reads an attribute instead of text: `@href`, `@src`, `@datetime`, anything
- `@text` = text content, `@html` = the element re-serialized as HTML
- A bare `@attr` with no selector means **the selected row itself** (`--select a --fields href=@href`)

---

## Options

```
--url URL               page to fetch
--select CSS            rows to iterate (default: table tr, li, .item, …)
--fields SPEC           field spec, see above
--out PATH              output file (default stdout)
--format csv|json       output format (default csv)
--limit N               stop after N rows
--timeout SECONDS       request timeout (default 25)
--ua STRING             User-Agent override
--header "K: V"         extra request header, repeatable
--dedupe                drop rows whose values are identical to an earlier row
--dump-selectors        print detected structure instead of rows
--version               print version
```

`-` as the URL reads the document from stdin.

---

## Honest limits

- **Server-rendered HTML only.** No JavaScript execution. If the site builds its DOM client-side,
  this tool sees whatever the server actually sent. (Check with `curl -s URL | head`.)
- **No CAPTCHA solving, no proxy rotation, no anti-bot circumvention.** This is a parser, not a
  stealth tool. Respect `robots.txt` and each site's terms — that part is on you.
- **Selectors break when sites redesign.** That is true of every scraper ever written; the
  `--dump-selectors` flag exists to make re-pointing them fast.
- **No XPath.** CSS only.

---

## Tests

```bash
python -m unittest test_page2data -v
```

The suite builds HTML fixtures in memory and asserts on parse output, so it runs offline and
takes milliseconds.

---

## License

MIT. See [LICENSE](LICENSE).

The Toolkit (pagination / batch / cookie jar / recipes) is sold separately under a commercial
license. Nothing in this repo is crippled or time-limited — it is the same engine, minus the
three features that only matter once you outgrow one page at a time.
