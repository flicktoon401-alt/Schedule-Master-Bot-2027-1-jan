from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

SEND = {"photo": ("send_photo", "photo"), "video": ("send_video", "video"),
        "animation": ("send_animation", "animation"), "document": ("send_document", "document")}


def keyboard(rows):
    """rows = [[(text, url) or (text, url, style)]]; style: primary | success | danger | None."""
    if not rows:
        return None
    def btn(x):
        t, u, *st = x
        return InlineKeyboardButton(text=t, url=u, style=(st[0] if st else None) or None)
    return InlineKeyboardMarkup(inline_keyboard=[[btn(x) for x in r] for r in rows])
