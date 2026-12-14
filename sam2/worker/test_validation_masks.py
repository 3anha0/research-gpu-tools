"""验收不能把空 ZIP 或全黑 PNG 当作有效分割结果。"""
import importlib.util
import io
import zipfile

from PIL import Image
import pytest


def archive(value):
    data = io.BytesIO()
    with zipfile.ZipFile(data, 'w') as output:
        if value is not None:
            image = io.BytesIO()
            Image.new('L', (3, 2), value).save(image, format='PNG')
            output.writestr('object_001/00000.png', image.getvalue())
    return data.getvalue()


@pytest.mark.parametrize('value', [None, 0])
def test_empty_segmentation_fails_acceptance(value):
    assert importlib.util.find_spec('validation_masks'), '缺少输出蒙版的像素验收。'
    from validation_masks import verify_mask_archive
    with pytest.raises(AssertionError):
        verify_mask_archive(archive(value), minimum_masks=1)


def test_real_png_pixels_are_counted():
    assert importlib.util.find_spec('validation_masks'), '缺少输出蒙版的像素验收。'
    from validation_masks import verify_mask_archive
    assert verify_mask_archive(archive(255), minimum_masks=1) == {
        'mask_files': 1, 'nonempty_masks': 1, 'foreground_pixels': 6}
