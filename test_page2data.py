#!/usr/bin/env python3
"""Tests for page2data. Run: python -m unittest discover -s . -p "test_*.py" -v"""

import io
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import page2data as p2d  # noqa: E402


SAMPLE = """
<!doctype html>
<html><body>
  <div id="list">
    <div class="item featured">
      <h2>Alpha Widget <span class="badge">new</span></h2>
      <span class="price">$19.00</span>
      <a href="/p/alpha" class="cta">Buy</a>
      <p class="desc">First   one
         with <b>bold</b> text</p>
    </div>
    <div class="item">
      <h2>Beta Widget</h2>
      <span class="price">$29.50</span>
      <a href="/p/beta" class="cta">Buy</a>
      <p class="desc">Second one</p>
    </div>
    <div class="item sold-out">
      <h2>Gamma Widget</h2>
      <span class="price">$0.00</span>
      <a href="/p/gamma" class="cta">Buy</a>
    </div>
  </div>
  <table id="tbl">
    <tr><th>Name</th><th>Qty</th></tr>
    <tr><td>Bolt</td><td>12</td></tr>
    <tr><td>Nut</td><td>340</td></tr>
  </table>
  <ul><li>a</li><li>b</li><li>c</li></ul>
  <script>var x = "<div class='item'>should not parse</div>";</script>
</body></html>
"""


class TestDom(unittest.TestCase):
    def setUp(self):
        self.root = p2d.parse_html(SAMPLE)

    def test_basic_select(self):
        items = p2d.Selector("div.item").select(self.root)
        self.assertEqual(len(items), 3)

    def test_child_combinator(self):
        # only direct children of #list
        direct = p2d.Selector("#list > div").select(self.root)
        self.assertEqual(len(direct), 3)
        deeper = p2d.Selector("#list div").select(self.root)
        self.assertEqual(len(deeper), 3)

    def test_descendant_chain(self):
        h2 = p2d.Selector("div.item h2").select(self.root)
        self.assertEqual(len(h2), 3)

    def test_class_and_id(self):
        self.assertEqual(len(p2d.Selector(".item.featured").select(self.root)), 1)
        self.assertEqual(len(p2d.Selector(".item.sold-out").select(self.root)), 1)
        self.assertEqual(len(p2d.Selector("#tbl").select(self.root)), 1)

    def test_star(self):
        self.assertGreater(len(p2d.Selector("div *").select(self.root)), 5)

    def test_script_ignored(self):
        # the fake item inside <script> must not become a node
        self.assertEqual(len(p2d.Selector("div.item").select(self.root)), 3)

    def test_children_only_selects_direct(self):
        node = p2d.Node("x", {})
        child = p2d.Node("y", {}, node)
        grand = p2d.Node("z", {}, child)
        node.children.append(child)
        child.children.append(grand)
        self.assertEqual(len(p2d.Selector("x > y").select(node)), 1)
        self.assertEqual(len(p2d.Selector("x > z").select(node)), 0)


class TestExtraction(unittest.TestCase):
    def setUp(self):
        self.root = p2d.parse_html(SAMPLE)

    def test_fields_and_attr(self):
        rows = p2d.extract_rows(
            self.root,
            p2d.Selector("div.item"),
            p2d.parse_fields("title:h2|price:.price|url:a@href"),
        )
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[0]["title"], "Alpha Widget new")   # text of h2 incl. nested span
        self.assertEqual(rows[0]["price"], "$19.00")
        self.assertEqual(rows[0]["url"], "/p/alpha")
        self.assertEqual(rows[1]["title"], "Beta Widget")

    def test_whitespace_collapse(self):
        rows = p2d.extract_rows(self.root, p2d.Selector("div.item"),
                                p2d.parse_fields("desc:.desc"))
        self.assertEqual(rows[0]["desc"], "First one with bold text")

    def test_missing_field_is_empty(self):
        rows = p2d.extract_rows(self.root, p2d.Selector("div.item"),
                                p2d.parse_fields("desc:.desc|nope:.nothing"))
        self.assertEqual(rows[2]["desc"], "")   # gamma has no .desc
        self.assertEqual(rows[2]["nope"], "")

    def test_table_rows(self):
        rows = p2d.extract_rows(self.root, p2d.Selector("#tbl tr"),
                                p2d.parse_fields("a=td:nth-child(1)|b=td:nth-child(2)"))
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[1]["a"], "Bolt")
        self.assertEqual(rows[1]["b"], "12")
        self.assertEqual(rows[2]["a"], "Nut")
        self.assertEqual(rows[2]["b"], "340")

    def test_nth_child_out_of_range(self):
        rows = p2d.extract_rows(self.root, p2d.Selector("#tbl tr"),
                                p2d.parse_fields("c=td:nth-child(9)"))
        self.assertEqual(len(rows), 3)
        self.assertTrue(all(r["c"] == "" for r in rows))

    def test_first_last_child(self):
        # the header row uses <th>, so only the two data rows have <td>
        firsts = p2d.Selector("#tbl tr td:first-child").select(self.root)
        self.assertEqual(len(firsts), 2)
        lasts = p2d.Selector("#tbl tr td:last-child").select(self.root)
        self.assertEqual(len(lasts), 2)
        # on a plain list, first/last are unambiguous
        self.assertEqual(len(p2d.Selector("ul li:first-child").select(self.root)), 1)
        self.assertEqual(len(p2d.Selector("ul li:last-child").select(self.root)), 1)

    def test_adjacent_sibling(self):
        # <div.item.featured> immediately followed by <div.item>
        sibs = p2d.Selector("div.featured + div.item").select(self.root)
        self.assertEqual(len(sibs), 1)

    def test_table_cells_positional(self):
        rows = p2d.extract_rows(self.root, p2d.Selector("#tbl tr"),
                                p2d.parse_fields("first:td"))
        # first td of each row
        self.assertEqual(rows[1]["first"], "Bolt")
        self.assertEqual(rows[2]["first"], "Nut")

    def test_dedupe(self):
        rows = [{"a": "1"}, {"a": "1"}, {"a": "2"}]
        self.assertEqual(len(p2d.dedupe(rows)), 2)


class TestCli(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def _write_sample(self, name="sample.html"):
        p = os.path.join(self.tmp, name)
        with open(p, "w", encoding="utf-8") as f:
            f.write(SAMPLE)
        return p

    def test_stdin_csv(self):
        sample = self._write_sample()
        out = os.path.join(self.tmp, "out.csv")
        old_stdin = sys.stdin
        try:
            sys.stdin = io.StringIO(SAMPLE)
            code = p2d.main(["-", "--select", "div.item",
                             "--fields", "title:h2|price:.price", "--out", out])
        finally:
            sys.stdin = old_stdin
        self.assertEqual(code, 0)
        with open(out, encoding="utf-8-sig") as f:
            text = f.read()
        self.assertIn("title,price", text)
        self.assertIn("Alpha Widget new,$19.00", text)

    def test_json_output(self):
        out = os.path.join(self.tmp, "out.json")
        old_stdin = sys.stdin
        try:
            sys.stdin = io.StringIO(SAMPLE)
            code = p2d.main(["-", "--select", "#tbl tr", "--fields", "cell:td",
                             "--out", out])
        finally:
            sys.stdin = old_stdin
        self.assertEqual(code, 0)
        with open(out, encoding="utf-8") as f:
            data = json.load(f)
        self.assertEqual(len(data), 3)
        self.assertEqual(data[1]["cell"], "Bolt")

    def test_limit(self):
        old_stdout = sys.stdout
        sys.stdout = io.StringIO()
        old_stdin = sys.stdin
        sys.stdin = io.StringIO(SAMPLE)
        try:
            p2d.main(["-", "--select", "li", "--fields", "v:li", "--limit", "2"])
            printed = sys.stdout.getvalue()
        finally:
            sys.stdout = old_stdout
            sys.stdin = old_stdin
        self.assertEqual(len(printed.strip().splitlines()), 3)  # header + 2 rows

    def test_bad_selector_exit_2(self):
        old_stdin = sys.stdin
        sys.stdin = io.StringIO(SAMPLE)
        try:
            code = p2d.main(["-", "--select", "div..bad", "--fields", "x:div"])
        finally:
            sys.stdin = old_stdin
        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
