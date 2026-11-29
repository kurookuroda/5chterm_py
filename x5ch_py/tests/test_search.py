"""search.py のバックエンド別テスト。

find 用フィクスチャ (find_result_fixture.html) は 2026-11-29 に
find.5ch.io の実応答から切り出したもの。合成HTMLではなく実物を使う。
"""
import asyncio
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from x5ch import search as search_mod
from x5ch.errors import SearchError

FIXTURE = pathlib.Path(__file__).parent / "find_result_fixture.html"


class StubFetcher:
    def __init__(self, body: bytes):
        self.body = body
        self.urls: list[str] = []

    async def fetch(self, url: str):
        self.urls.append(url)
        return self.body, {}


class StubHistory:
    async def get_last_read(self, board_url: str, dat_file: str) -> int:
        return 0


class FindBackendTest(unittest.TestCase):
    def test_parses_real_find_html(self):
        body = FIXTURE.read_bytes()
        fetcher = StubFetcher(body)
        results = asyncio.run(
            search_mod.search_global(fetcher, StubHistory(), "楽天証券", backend="find")
        )
        self.assertTrue(fetcher.urls[0].startswith("https://find.5ch.io/search?q="))
        self.assertEqual(len(results), 3)

        first = results[0]
        self.assertEqual(first.dat_file, "1795860860.dat")
        self.assertEqual(first.board_url, "https://greta.5ch.io/poverty/")
        self.assertEqual(first.count, 508)
        # 末尾の [数字] 注記と (件数) が題名から除かれていること
        self.assertNotIn("[862423712]", first.title)
        self.assertTrue(first.title.startswith("【悲報】楽天ユーザー"))

        second = results[1]
        self.assertEqual(second.title, "楽天証券 part224")
        self.assertEqual(second.count, 285)

    def test_unknown_backend_raises(self):
        fetcher = StubFetcher(b"")
        with self.assertRaises(SearchError):
            asyncio.run(
                search_mod.search_global(fetcher, StubHistory(), "x", backend="nope")
            )


class RouterFetcher:
    """URLの前方一致で応答を振り分けるスタブ。値は bytes か例外。"""

    def __init__(self, routes: dict):
        self.routes = routes
        self.urls: list[str] = []

    async def fetch(self, url: str):
        self.urls.append(url)
        for prefix, resp in self.routes.items():
            if url.startswith(prefix):
                if isinstance(resp, Exception):
                    raise resp
                return resp, {}
        raise AssertionError(f"unexpected url: {url}")


FIND_HTML = pathlib.Path(__file__).parent.joinpath("find_result_fixture.html").read_bytes()
FF5CH_HTML = (
    '<a href="https://medaka.5ch.io/test/read.cgi/market/1791329113/">'
    "GMOクリック証券@part110 (21)</a>"
).encode()


class AutoBackendTest(unittest.TestCase):
    def test_find_success_skips_ff5ch(self):
        fetcher = RouterFetcher(
            {"https://find.5ch.io/": FIND_HTML, "https://ff5ch.syoboi.jp/": FF5CH_HTML}
        )
        results = asyncio.run(search_mod.search_global(fetcher, StubHistory(), "楽天証券"))
        self.assertEqual(len(results), 3)
        self.assertEqual(len(fetcher.urls), 1)
        self.assertTrue(fetcher.urls[0].startswith("https://find.5ch.io/"))

    def test_find_error_falls_back_to_ff5ch(self):
        from x5ch.errors import FetchError

        fetcher = RouterFetcher(
            {
                "https://find.5ch.io/": FetchError("HTTP Error: 500"),
                "https://ff5ch.syoboi.jp/": FF5CH_HTML,
            }
        )
        results = asyncio.run(search_mod.search_global(fetcher, StubHistory(), "GMO"))
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].title, "GMOクリック証券@part110")
        self.assertEqual(len(fetcher.urls), 2)

    def test_find_empty_falls_back_to_ff5ch(self):
        fetcher = RouterFetcher(
            {"https://find.5ch.io/": b"<html></html>", "https://ff5ch.syoboi.jp/": FF5CH_HTML}
        )
        results = asyncio.run(search_mod.search_global(fetcher, StubHistory(), "GMO"))
        self.assertEqual(len(results), 1)
        self.assertEqual(len(fetcher.urls), 2)


class Ff5chBackendTest(unittest.TestCase):
    def test_ff5ch_backend(self):
        fetcher = StubFetcher(FF5CH_HTML)
        results = asyncio.run(
            search_mod.search_global(fetcher, StubHistory(), "GMO", backend="ff5ch")
        )
        self.assertTrue(fetcher.urls[0].startswith("https://ff5ch.syoboi.jp/?q="))
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].title, "GMOクリック証券@part110")
        self.assertEqual(results[0].count, 21)


if __name__ == "__main__":
    unittest.main()


class SortResultsTest(unittest.TestCase):
    def _mk(self, dat: str, count: int):
        from x5ch.models import ThreadInfo

        return ThreadInfo(
            dat_file=f"{dat}.dat", title="t", count=count, ikioi=0.0,
            board_url="https://medaka.5ch.io/market/", last_read=0,
            url=f"https://medaka.5ch.io/test/read.cgi/market/{dat}/",
        )

    def test_sort_new_uses_dat_desc(self):
        rs = [self._mk("1700000000", 5), self._mk("1790000000", 1), self._mk("1750000000", 9)]
        out = search_mod.sort_results(rs, "new")
        self.assertEqual([r.dat_file for r in out],
                         ["1790000000.dat", "1750000000.dat", "1700000000.dat"])

    def test_sort_count_and_asis_and_unknown(self):
        rs = [self._mk("1700000000", 5), self._mk("1790000000", 1)]
        self.assertEqual(search_mod.sort_results(rs, "count")[0].count, 5)
        self.assertEqual(search_mod.sort_results(rs, "asis"), rs)
        with self.assertRaises(SearchError):
            search_mod.sort_results(rs, "bogus")
