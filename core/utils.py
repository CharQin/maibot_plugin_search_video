import html
import re

_TAG_PATTERN = re.compile(r"<[^>]*>")


def html_to_text(value: object) -> str:
    """去除搜索接口标题中的高亮标签，并解码 HTML 实体。"""
    text = html.unescape(str(value or ""))
    return " ".join(_TAG_PATTERN.sub(" ", text).split())


def duration_to_seconds(duration_str):
    """将视频时长转换为秒，无法解析时返回 0。"""
    if duration_str is None or isinstance(duration_str, bool):
        return 0
    if isinstance(duration_str, (int, float)):
        try:
            return max(0, int(duration_str))
        except (OverflowError, ValueError):
            return 0

    parts = str(duration_str).strip().split(":")
    if not 1 <= len(parts) <= 3:
        return 0
    try:
        values = [int(part.strip()) for part in parts]
    except (TypeError, ValueError):
        return 0
    if any(value < 0 for value in values):
        return 0

    if len(values) == 3:
        hours, minutes, seconds = values
        return hours * 3600 + minutes * 60 + seconds
    if len(values) == 2:
        minutes, seconds = values
        return minutes * 60 + seconds
    return values[0]
