import asyncio
import logging
from io import BytesIO

from PIL import Image, ImageDraw, ImageFont

from .config import PluginConfig
from .utils import html_to_text

logger = logging.getLogger(__name__)


class VideoCardTheme:
    card_width: int = 300
    card_height: int = 250
    thumb_height: int = 168
    margin: int = 16
    corner_radius: int = 10
    font_size: int = 16
    card_bg: str = "#ffffff"
    canvas_bg: str = "#f5f5f5"
    title_color: str = "#000000"
    sub_text_color: str = "#666666"
    overlay_text_color: str = "#ffffff"
    gradient_height: int = 40
    gradient_max_alpha: int = 180

    def load_font(self, font_path: str) -> ImageFont.FreeTypeFont:
        return ImageFont.truetype(font_path, self.font_size)


class VideoCardRenderer:
    def __init__(
        self,
        config: PluginConfig,
        theme: VideoCardTheme | None = None,
    ):
        self.cfg = config
        self.theme = theme or VideoCardTheme()
        self.font = self.theme.load_font(str(self.cfg.font_path))

    def format_count(self, count: int) -> str:
        if count >= 10000:
            return f"{count / 10000:.1f}万"
        if count >= 1000:
            return f"{count / 1000:.1f}k"
        return str(count)

    @staticmethod
    def _fit_thumb(
        image: Image.Image,
        width: int,
        height: int,
    ) -> Image.Image:
        fitted = Image.new("RGB", (width, height), "#000000")
        thumb = image.convert("RGB").copy()
        if hasattr(Image, "Resampling"):
            resample = Image.Resampling.LANCZOS
        else:
            resample = Image.LANCZOS  # type: ignore
        thumb.thumbnail((width, height), resample)
        x = (width - thumb.width) // 2
        y = (height - thumb.height) // 2
        fitted.paste(thumb, (x, y))
        return fitted

    async def draw_card(
        self,
        video: dict,
        index: int,
        cover_map: dict[str, Image.Image],
    ) -> Image.Image:
        try:
            theme = self.theme
            font = self.font

            card = Image.new(
                "RGBA",
                (theme.card_width, theme.card_height),
                theme.card_bg,
            )
            draw = ImageDraw.Draw(card)

            raw_url = str(video.get("cover") or video.get("pic") or "").strip()
            pic_url = raw_url if raw_url.startswith("http") else ("https:" + raw_url)
            thumb = cover_map.get(pic_url) or Image.new(
                "RGB",
                (theme.card_width, theme.thumb_height),
                "#e5e5e5",
            )
            thumb = self._fit_thumb(thumb, theme.card_width, theme.thumb_height)
            card.paste(thumb, (0, 0))

            alpha_gradient = Image.new(
                "L",
                (theme.card_width, theme.gradient_height),
                color=0,
            )
            gradient_draw = ImageDraw.Draw(alpha_gradient)
            for y in range(theme.gradient_height):
                alpha = int(
                    theme.gradient_max_alpha * ((y + 1) / theme.gradient_height)
                )
                gradient_draw.line([(0, y), (theme.card_width, y)], fill=alpha)

            overlay = Image.new(
                "RGBA",
                (theme.card_width, theme.gradient_height),
                color=(0, 0, 0, 255),
            )
            overlay.putalpha(alpha_gradient)
            card.paste(
                overlay,
                (0, theme.thumb_height - theme.gradient_height),
                overlay,
            )

            draw.text(
                (8, theme.thumb_height - 20),
                self.format_count(int(video.get("play", 0) or 0)),
                font=font,
                fill=theme.overlay_text_color,
            )
            duration = str(video.get("duration") or "0:00")
            duration_width = draw.textlength(duration, font=font)
            draw.text(
                (theme.card_width - 8 - duration_width, theme.thumb_height - 20),
                duration,
                font=font,
                fill=theme.overlay_text_color,
            )

            raw_title = html_to_text(video.get("title"))
            title = self._fit_title(draw, raw_title, theme.card_width - 16, font)
            draw.text(
                (8, theme.thumb_height + 8),
                title,
                font=font,
                fill=theme.title_color,
            )

            author = self._ellipsize(
                draw,
                self._build_author_text(video),
                theme.card_width - 16,
                font,
            )
            draw.text(
                (8, theme.thumb_height + 60),
                author,
                font=font,
                fill=theme.sub_text_color,
            )

            index_text = str(index)
            index_width = draw.textlength(index_text, font=font)
            draw.text(
                (theme.card_width - 8 - index_width, theme.card_height - 20),
                index_text,
                font=font,
                fill=theme.sub_text_color,
            )

            mask = Image.new("L", (theme.card_width, theme.card_height), 0)
            mask_draw = ImageDraw.Draw(mask)
            mask_draw.rounded_rectangle(
                (0, 0, theme.card_width, theme.card_height),
                radius=theme.corner_radius,
                fill=255,
            )
            card.putalpha(mask)
            return card

        except (ValueError, OSError, TypeError) as exc:
            logger.error("render card failed: %s", exc)
            return Image.new(
                "RGBA",
                (self.theme.card_width, self.theme.card_height),
                self.theme.card_bg,
            )

    async def render_video_list_image(
        self,
        video_list: list,
        cover_map: dict[str, Image.Image],
    ) -> bytes:
        theme = self.theme
        tasks = [
            self.draw_card(video, index=i + 1, cover_map=cover_map)
            for i, video in enumerate(video_list)
        ]
        cards = await asyncio.gather(*tasks)

        rows: list[Image.Image] = []
        per_row = self.cfg.cards_per_row
        for i in range(0, len(cards), per_row):
            row_cards = cards[i : i + per_row]
            row_width = per_row * theme.card_width + (per_row + 1) * theme.margin
            row_img = Image.new(
                "RGBA",
                (row_width, theme.card_height + 2 * theme.margin),
                theme.canvas_bg,
            )
            for j, card in enumerate(row_cards):
                x = theme.margin + j * (theme.card_width + theme.margin)
                row_img.paste(card, (x, theme.margin), card)
            rows.append(row_img)

        total_width = rows[0].width
        total_height = sum(row.height for row in rows)
        canvas = Image.new("RGBA", (total_width, total_height), theme.canvas_bg)

        y_offset = 0
        for row in rows:
            canvas.paste(row, (0, y_offset), row)
            y_offset += row.height

        final_image = Image.new("RGB", canvas.size, theme.canvas_bg)
        final_image.paste(canvas, mask=canvas.split()[3])

        buffer = BytesIO()
        final_image.save(buffer, format="JPEG", quality=self.cfg.jpeg_quality)
        return buffer.getvalue()

    @staticmethod
    def _take_line(
        draw: ImageDraw.ImageDraw,
        text: str,
        max_width: float,
        font: ImageFont.FreeTypeFont,
    ) -> tuple[str, str]:
        if not text:
            return "", ""
        width = 0.0
        split_at = 0
        for index, char in enumerate(text):
            char_width = draw.textlength(char, font=font)
            if split_at and width + char_width > max_width:
                break
            width += char_width
            split_at = index + 1
        return text[:split_at], text[split_at:].lstrip()

    @classmethod
    def _fit_title(
        cls,
        draw: ImageDraw.ImageDraw,
        text: str,
        max_width: float,
        font: ImageFont.FreeTypeFont,
        max_lines: int = 2,
    ) -> str:
        remaining = text
        lines: list[str] = []
        for line_index in range(max_lines):
            if not remaining:
                break
            line, remaining = cls._take_line(draw, remaining, max_width, font)
            if line_index == max_lines - 1 and remaining:
                line = cls._ellipsize(draw, line + "…", max_width, font)
            lines.append(line)
        return "\n".join(lines) or "无标题"

    @staticmethod
    def _ellipsize(
        draw: ImageDraw.ImageDraw,
        text: str,
        max_width: float,
        font: ImageFont.FreeTypeFont,
    ) -> str:
        if draw.textlength(text, font=font) <= max_width:
            return text
        ellipsis = "…"
        trimmed = text
        while trimmed and draw.textlength(trimmed + ellipsis, font=font) > max_width:
            trimmed = trimmed[:-1]
        return trimmed.rstrip() + ellipsis

    @staticmethod
    def _build_author_text(video: dict) -> str:
        return str(video.get("author") or "").strip() or "-"
