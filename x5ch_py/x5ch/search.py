"""全板横断検索。Crystal版 fivechbrowser/search.cr に対応。

検索バックエンドは2つある。
- find: 公式 find.5ch.io のスレタイ検索。拾う範囲が広いが並びは勢い順で緩い。
- ff5ch: ff5ch.syoboi.jp のスレタイ検索。題名一致の精度は高いが件数は少ない。
既定の backend="auto" は find を主、ff5ch を副とし、find がエラーになるか
0件だった場合に ff5ch へ自動で切り替える。
どちらも結果HTMLから read.cgi リンクを抜く方式で、得られる情報は同等。
"""
from __future__ import annotations

import html
import re
from urllib.parse import quote_plus

from .errors import FetchError, SearchError
from .fetch import Fetcher
from .models import ThreadInfo
from .parse import HTML_TAG_PATTERN
from .threads import HistoryStore

SEARCH_BASE_URL = "https://ff5ch.syoboi.jp/?q="
FIND_SEARCH_BASE_URL = "https://find.5ch.io/search?q="

SEARCH_RESULT_PATTERN = re.compile(
    r'<a\s+[^>]*href="(https?://[^.]+\.5ch\.(?:net|io)/test/read\.cgi/[^/]+/\d+/?)"[^>]*>(.+?)</a>',
    re.IGNORECASE,
)
# find.5ch.io の結果は <a class="list_line_link" href="//host/test/read.cgi/...">
# の中に <div class="list_line_link_title">題名 (件数)</div> が入る形。
FIND_RESULT_PATTERN = re.compile(
    r'<a\s+class="list_line_link"\s+href="(//[^.]+\.5ch\.(?:net|io)/test/read\.cgi/[^/]+/\d+/?)"[^>]*>'
    r"\s*<div class=\"list_line_link_title\">(.*?)</div>",
    re.IGNORECASE | re.DOTALL,
)
THREAD_URL_PATTERN = re.compile(
    r"(?:https?:)?//([^.]+)\.5ch\.(?:net|io)/test/read\.cgi/([^/]+)/(\d+)/?"
)
TITLE_COUNT_PATTERN = re.compile(r"^(.*)\((\d+)\)$")
# find は題名の末尾に [数字] の注記を付けることがある (例: "...購入www [862423712] (508)")。
FIND_TITLE_NOTE_PATTERN = re.compile(r"\s*\[\d+\]$")


def to_valid_utf8(body: bytes) -> str:
    """ff5chはUTF-8で応答するため、妥当性チェックのみ行う(不正バイトは置換文字に)。"""
    return body.decode("utf-8", errors="replace")


def _clean_title(raw_title: str, *, unescape: bool, strip_note: bool) -> tuple[str, int]:
    title = HTML_TAG_PATTERN.sub("", raw_title).strip()
    if unescape:
        title = html.unescape(title)
    count = 0
    cm = TITLE_COUNT_PATTERN.match(title)
    if cm:
        title = cm.group(1).strip()
        try:
            count = int(cm.group(2))
        except ValueError:
            count = 0
    if strip_note:
        title = FIND_TITLE_NOTE_PATTERN.sub("", title).strip()
    return title, count


async def _collect_results(
    matches, history: HistoryStore, *, unescape: bool, strip_note: bool
) -> list[ThreadInfo]:
    results: list[ThreadInfo] = []

    for full_url, raw_title in matches:
        url_parts = THREAD_URL_PATTERN.match(full_url)
        if not url_parts:
            continue

        server, board_name, dat_num = url_parts.group(1), url_parts.group(2), url_parts.group(3)
        title, count = _clean_title(raw_title, unescape=unescape, strip_note=strip_note)

        board_url = f"https://{server}.5ch.io/{board_name}/"
        dat_file = f"{dat_num}.dat"
        last_read = await history.get_last_read(board_url, dat_file)

        results.append(
            ThreadInfo(
                dat_file=dat_file,
                title=title,
                count=count,
                ikioi=0.0,
                board_url=board_url,
                last_read=last_read,
                url=f"https://{server}.5ch.io/test/read.cgi/{board_name}/{dat_num}/",
            )
        )

    return results


async def _search_with(
    fetcher: Fetcher, history: HistoryStore, keyword: str, backend: str
) -> list[ThreadInfo]:
    if backend == "ff5ch":
        search_url = SEARCH_BASE_URL + quote_plus(keyword)
        pattern = SEARCH_RESULT_PATTERN
        unescape = False
        strip_note = False
    elif backend == "find":
        search_url = FIND_SEARCH_BASE_URL + quote_plus(keyword)
        pattern = FIND_RESULT_PATTERN
        unescape = True
        strip_note = True
    else:
        raise SearchError(f"未知の検索バックエンド: {backend}")

    try:
        body, _ = await fetcher.fetch(search_url)
    except FetchError as ex:
        raise SearchError(f"検索エラー: {ex}") from ex

    html_content = to_valid_utf8(body)
    matches = [(m.group(1), m.group(2)) for m in pattern.finditer(html_content)]
    return await _collect_results(matches, history, unescape=unescape, strip_note=strip_note)


async def search_global(
    fetcher: Fetcher, history: HistoryStore, keyword: str, backend: str = "auto"
) -> list[ThreadInfo]:
    """キーワードで全板横断検索を行う。

    backend は "auto" (既定: find を主に、失敗・0件なら ff5ch へ切替)、
    "find"、"ff5ch" のいずれか。
    """
    if backend != "auto":
        return await _search_with(fetcher, history, keyword, backend)

    try:
        results = await _search_with(fetcher, history, keyword, "find")
    except SearchError:
        results = []
    if results:
        return results
    return await _search_with(fetcher, history, keyword, "ff5ch")


def sort_results(results: list[ThreadInfo], mode: str) -> list[ThreadInfo]:
    """検索結果を並べ替える。

    mode:
    - "asis": バックエンドが返した順のまま (find なら勢い順)。
    - "new": スレ立て時刻の新しい順。dat番号 (UNIX時刻) の降順で代用する。
    - "count": レス数の多い順。
    """
    if mode == "asis":
        return results
    if mode == "new":
        return sorted(results, key=lambda r: int(r.dat_file.split(".")[0]), reverse=True)
    if mode == "count":
        return sorted(results, key=lambda r: r.count, reverse=True)
    raise SearchError(f"未知のソート方式: {mode}")
