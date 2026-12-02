import html
import re

_TAG_PATTERN = re.compile(r"<[^>]*>")


def html_to_text(value: object) -> str:
    """去除搜索接口标题中的高亮标签，并解码 HTML 实体。"""
    text = html.unescape(str(value or ""))
    return " ".join(_TAG_PATTERN.sub(" ", text).split())


def duration_to_seconds(duration_str):
    """将视频时长从 'HH:MM:SS'、'MM:SS' 或 'SS' 格式转换为秒"""
    if not duration_str:
        return 0
    seconds = 0
    parts = duration_str.split(":")
    for i, part in enumerate(reversed(parts)):
        if i == 0:
            seconds += int(part)
        elif i == 1:
            seconds += int(part) * 60
        elif i == 2:
            seconds += int(part) * 3600
    return seconds
