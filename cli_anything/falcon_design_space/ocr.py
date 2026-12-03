"""Windows built-in OCR (Windows.Media.Ocr) on PIL images. No external engine needed."""
import asyncio


def _engine():
    from winrt.windows.media.ocr import OcrEngine
    eng = OcrEngine.try_create_from_user_profile_languages()
    if eng is None:
        raise RuntimeError("No Windows OCR language available")
    return eng


async def _recognize(image):
    from winrt.windows.graphics.imaging import SoftwareBitmap, BitmapPixelFormat, BitmapAlphaMode
    from winrt.windows.storage.streams import DataWriter
    img = image.convert("RGBA")
    # BGRA8 premultiplied is what the OCR engine accepts
    r, g, b, a = img.split()
    from PIL import Image
    bgra = Image.merge("RGBA", (b, g, r, a)).tobytes()
    writer = DataWriter()
    writer.write_bytes(bgra)
    buf = writer.detach_buffer()
    bmp = SoftwareBitmap.create_copy_from_buffer(buf, BitmapPixelFormat.BGRA8, img.width, img.height,
                                                 BitmapAlphaMode.PREMULTIPLIED)
    result = await _engine().recognize_async(bmp)
    lines = []
    for line in result.lines:
        words = []
        for w in line.words:
            br = w.bounding_rect
            words.append(dict(text=w.text, x=br.x, y=br.y, w=br.width, h=br.height))
        lines.append(dict(text=line.text, words=words))
    return lines


def recognize(image, scale=1.0):
    """Return OCR lines with word boxes (in the coordinates of `image` before scaling)."""
    if scale != 1.0:
        image = image.resize((int(image.width * scale), int(image.height * scale)))
    lines = asyncio.run(_recognize(image))
    if scale != 1.0:
        for line in lines:
            for w in line["words"]:
                for k in ("x", "y", "w", "h"):
                    w[k] = w[k] / scale
    return lines
