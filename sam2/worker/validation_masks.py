"""GPU 验收读取实际导出的 PNG，避免空结果被误判为成功。"""
import io
import zipfile

from PIL import Image


def verify_mask_archive(data, minimum_masks=1):
    masks = nonempty = pixels = 0
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        for name in archive.namelist():
            if not name.startswith('object_') or not name.endswith('.png'):
                continue
            with Image.open(io.BytesIO(archive.read(name))) as image:
                histogram = image.convert('L').histogram()
                foreground = sum(histogram[1:])
            masks += 1
            nonempty += int(foreground > 0)
            pixels += foreground
    assert masks >= minimum_masks, '实际导出 PNG 蒙版数量不足。'
    assert nonempty > 0 and pixels > 0, '实际导出蒙版没有前景像素。'
    return dict(mask_files=masks, nonempty_masks=nonempty, foreground_pixels=pixels)
