"""Markdown structure and source spans for generated local image destinations."""

import re
from urllib.parse import unquote

from markdown_it import MarkdownIt
from markdown_it.rules_inline import image
from mdit_py_plugins.dollarmath import dollarmath_plugin

from . import PaperError

ASSET_PREFIX = "./assets/"
_ASSET_DEST = re.compile(r"\(\s*(?P<bracket><)?(?P<uri>\./assets/[^/\\()<>?#\s]+)(?(bracket)>)(?=\s|\))")
_ASSET_META = "paper2obs_asset"


def _track_image(state, silent):
    start = state.pos
    if not image(state, silent):
        return False
    if not silent:
        token = state.tokens[-1]
        # The image rule records the exact alt text, including any escapes or nested brackets.
        match = _ASSET_DEST.match(state.src, start + len(token.content) + len("![]"))
        if match and token.attrGet("src") == state.md.normalizeLink(match["uri"]):
            filename = unquote(match["uri"][len(ASSET_PREFIX):])
            if filename not in {".", ".."} and not re.search(r"[/\\\x00]", filename):
                token.meta[_ASSET_META] = (*match.span("uri"), filename)
    return True


MD = MarkdownIt("commonmark").enable("table").use(dollarmath_plugin)
MD.inline.ruler.at("image", _track_image)


def asset_images(tokens):
    """Yield actual inline images produced with the workspace's local asset syntax."""
    for token in tokens:
        if token.type == "inline" and token.map:
            for child in token.children or ():
                if asset := child.meta.get(_ASSET_META):
                    start, end, filename = asset
                    yield token, start, end, filename


def rewrite_asset_images(tokens, lines: list[str], folder: str) -> None:
    edits = []
    for token, start, end, _ in asset_images(tokens):
        content = token.content
        line_no = token.map[0] + content.count("\n", 0, start)
        line_start = content.rfind("\n", 0, start) + 1
        line_end = content.find("\n", end)
        inline_line = content[line_start:] if line_end == -1 else content[line_start:line_end]
        indent = lines[line_no].find(inline_line)
        if indent < 0:
            raise PaperError("无法定位要发布的截图链接。")
        edits.append((line_no, indent + start - line_start))
    for line_no, start in sorted(edits, reverse=True):
        line = lines[line_no]
        lines[line_no] = f"{line[:start]}./{folder}/{line[start + len(ASSET_PREFIX):]}"
