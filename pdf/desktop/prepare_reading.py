"""生成供翻译使用的精简正文，原始解析结果保持不变。"""
import json
from pathlib import Path
import re


def prepare(cache: Path):
    data = json.loads((cache / 'structured_content.json').read_text(encoding='utf-8'))
    parts, references, index, warnings = [], [], [], []
    skipped = {'header', 'footer', 'page_number', 'page_footnote'}
    for page in data['pages']:
        number = page['page_idx'] + 1
        page_parts = [f'<!-- 原文第 {number} 页 -->']
        headings = []
        for block in page['blocks']:
            kind = block['type']
            content = block.get('content', '')
            if not isinstance(content, str):
                continue
            if kind == 'ref_text':
                references.append(content)
                continue
            if kind in skipped:
                continue
            if kind in ('doc_title', 'paragraph_title'):
                headings.append(content)
                content = ('#' if kind == 'doc_title' else '##') + ' ' + content
            elif kind == 'equation':
                content = '$$\n' + content + '\n$$'
            elif kind in ('image', 'chart', 'table'):
                image = block.get('image_source')
                if image:
                    page_parts.append(f'![原文第{number}页素材]({image})')
            if content.strip():
                page_parts.append(content)
            for caption in block.get('captions', []):
                if caption.get('content'):
                    page_parts.append(caption['content'])
            suspicious = sorted(set(re.findall('[\ue000-\uf8ff]', '\n'.join(page_parts))))
            if suspicious:
                warnings.append({'page': number, 'private_use_characters': suspicious})
        if len(page_parts) > 1:
            parts.append('\n\n'.join(page_parts))
        index.append({'page': number, 'headings': headings,
                      'block_count': len(page['blocks'])})
    text = '\n\n'.join(parts) + '\n'
    (cache / 'translation_input.md').write_text(text, encoding='utf-8')
    (cache / 'references.md').write_text('\n\n'.join(references) + '\n', encoding='utf-8')
    # 只报告可确定的字形风险，不擅自替换数学变量。
    unique = {json.dumps(w, ensure_ascii=False, sort_keys=True): w for w in warnings}
    (cache / 'reading_index.json').write_text(json.dumps(
        {'pages': index, 'warnings': list(unique.values()),
         'notice': 'OCR 可能误读数学字形；翻译关键公式和参数时对照原图。正文未包含参考文献、页眉页脚，原始 markdown.md 保留完整内容。'},
        ensure_ascii=False, indent=2), encoding='utf-8')
    return {'translation_input_characters': len(text), 'reference_count': len(references)}


if __name__ == '__main__':
    import sys
    print(json.dumps(prepare(Path(sys.argv[1]))))
