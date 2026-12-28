"""Check the P08D-7 course package offline. No extraction, network, or model calls."""
from __future__ import annotations

import base64
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import re
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile

ROOT = Path(__file__).resolve().parents[1]
MATERIALS = ROOT / '交付文档' / '大作业完整汇报'
DECK = '大作业完整汇报_模板1讲解增强版.pptx'
REPORT = '需求分析与软件设计说明书.docx'
GUIDE = '逐页讲稿与演示指南.docx'
LIST = '材料清单与使用说明.docx'
NOTES = '交付校验与限制.json'
INDEX = '内容校验.json'
PDF = '汇报演示预览.pdf'
VIEWER = '离线演示.html'
FIGURES = ('整体用例图', '分析类图', '体系结构图', '精化类图', '交互图',
           '活动图', '状态图', '应用数据模型', '源码修复细化用例图')
FIGURE_PAGES = (6, 10, 15, 16, 11, 12, 13, 17, 9)
METHODS = ('B0', 'B1', 'B2', 'A0')


def require(ok: bool, message: str) -> None:
    if not ok:
        raise ValueError(message)


def evidence(name: str) -> dict:
    return json.loads((ROOT / 'evidence' / (name + '.json')).read_text(encoding='utf-8-sig'))


def xml_text(el: ET.Element) -> str:
    return ''.join(part.text or '' for part in el.iterfind('.//{*}t'))


def inventory(folder: Path) -> None:
    expected = {DECK, REPORT, GUIDE, LIST, PDF, VIEWER, NOTES, INDEX}
    for i, fig in enumerate(FIGURES, 1):
        expected.add(f'图示/{i:02d}{fig}.png')
        source = '修复活动图' if fig == '活动图' else fig
        expected.add(f'UML可编辑源码/{source}.puml')
    files = {p.relative_to(folder).as_posix() for p in folder.rglob('*') if p.is_file()}
    require(files == expected, f'交付文件清单不一致 {sorted(files ^ expected)}')
    info = json.loads((folder / NOTES).read_text(encoding='utf-8'))
    checksums = info['files_sha256']
    require(set(checksums) == expected - {NOTES}, '交付记录的摘要列表不完整')
    with ZipFile(folder.with_suffix('.zip')) as package:
        names = package.namelist()
        require(len(names) == len(expected) and set(names) == expected, '压缩包缺件、重复或含额外文件')
        for name in names:
            data = (folder / name).read_bytes()
            require(bool(data) and package.read(name) == data, f'压缩包内容不一致 {name}')
            if name != NOTES:
                require(sha256(data).hexdigest() == checksums[name], f'文件摘要不一致 {name}')
            if name.endswith('.puml'):
                require(data.startswith(b'@startuml') and data.strip().endswith(b'@enduml'),
                        f'UML 源码不完整 {name}')


def read_viewer(folder: Path) -> dict:
    viewer = (folder / VIEWER).read_text(encoding='utf-8')

    def embedded(element: str):
        prefix = f'<script type="application/json" id="{element}">'
        require(viewer.count(prefix) == 1, f'离线网页缺少 {element}')
        return json.loads(viewer.split(prefix, 1)[1].split('</script>', 1)[0])

    slides = embedded('images-json')
    dataset = embedded('dataset-json')
    require(len(slides) == len(dataset['pages']) == 39, '网页与讲稿页数不符')
    for n, uri in enumerate(slides, 1):
        head, data = uri.split(',', 1)
        image = base64.b64decode(data, validate=True)
        require(head == 'data:image/webp;base64' and image[8:12] == b'WEBP'
                and int.from_bytes(image[4:8], 'little') + 8 == len(image), f'第 {n} 页图片无效')
    require("connect-src 'none'" in viewer, '离线演示未禁用网络连接')
    return dataset


def check_member_summary(folder: Path) -> None:
    """Compare the member-reported aggregate with the original experiment and handout."""
    quality = evidence('p08d5-summary')
    members = evidence('p08d5-member-confirmation')
    records = [r for r in quality['records'] if r['confirmed_defects']]
    require(members['observations_sha256'] == quality['observations_sha256']
            and len({r['slot_id'] for r in records}) == len(records) == quality['overall']['detected'] == 84
            and len({r['task_id'] for r in records}) == quality['overall']['detected_tasks']
            == members['distinct_tasks'] == 25, '双人复核汇总与正式告警批次不符')
    require(members['reviewers'] == members['signed_reviewers'] == 2
            and members['judged_per_reviewer'] == len(records)
            and members['false_alarms_per_reviewer'] == [0, 0]
            and members['alert'] == {'eligible': 84, 'judged': 84, 'false_alarm': 0,
                                     'false_alarm_rate': 0.0, 'pending': 0},
            '双人签署汇总有变，请重新核对人工误报率')
    alerts = json.loads((folder / INDEX).read_text(encoding='utf-8'))['alerts']
    require(alerts['source'] == 'evidence/p08d5-member-confirmation.json'
            and alerts['human'] == members['alert']
            and all(alerts[k] == members[k] for k in ('reviewers', 'signed_reviewers', 'judged_per_reviewer',
                                                       'false_alarms_per_reviewer', 'distinct_tasks')),
            '内容校验与双人复核汇总不一致')


def check_documents(folder: Path, data: dict) -> tuple[dict, str]:
    with ZipFile(folder / GUIDE) as guide:
        pars = ET.fromstring(guide.read('word/document.xml')).findall('.//{*}p')
    lines = [xml_text(p) for p in pars]
    with ZipFile(folder / LIST) as checklist:
        checklist_text = xml_text(ET.fromstring(checklist.read('word/document.xml')))
    rate = '人工误报率为 0%（0/84）'
    for label, text in [('讲稿', ''.join(lines)), ('材料清单', checklist_text)]:
        require(rate in text and '签署' in text, f'{label}缺少签署结论或误报率')
    readme = (ROOT / 'README.md').read_text(encoding='utf-8-sig')
    for prefix in ('python -m web.server --port 8770', 'python -m web.server --port 8765',
                   'python -m web.server --port 8771', 'python -m web.server --port 8766',
                   'python -m scripts.verify_p08d6', 'docker image inspect sha256:', '$image = docker'):
        cmd = next((s for s in lines if s.startswith(prefix)), None)
        require(cmd is not None and cmd in readme.splitlines(), f'讲稿启动命令与 README 不同 {prefix}')
    require(len(re.findall(rb'/Type\s*/Page\b', (folder / PDF).read_bytes())) == 39, 'PDF 页数不符')
    tables = {}
    with ZipFile(folder / DECK) as pres:
        require(sum(bool(re.fullmatch(r'ppt/slides/slide\d+\.xml', s))
                    for s in pres.namelist()) == 39, 'PPT 页数不符')
        for i, material in enumerate(data['pages'], 1):
            slide = ET.fromstring(pres.read(f'ppt/slides/slide{i}.xml'))
            notes = xml_text(ET.fromstring(pres.read(f'ppt/notesSlides/notesSlide{i}.xml')))
            header = f'{i:02d}　{material["title"]}'
            require(material['title'] in xml_text(slide) and header in lines, f'第 {i} 页标题不一致')
            require(lines[lines.index(header)+1] == material['cue'] and material['cue'] in notes
                    and material['source'] and all(s in notes for s in material['source']),
                    f'第 {i} 页讲稿、备注或资料来源不一致')
            if i == 29:
                require(rate in xml_text(slide)
                        and all(term in xml_text(slide) and term in material['cue']
                                for term in ('两名项目成员', '独立复核', '84 条正式告警', '签署'))
                        and any(s.startswith('evidence/p08d5-member-confirmation.json，')
                                for s in material['source']), '第 29 页人工复核结论或来源不符')
            for ref in material['source']:
                if ref.startswith(('需求分析与软件设计说明书，', '逐页讲稿与演示指南，')):
                    continue
                for path in ref.split('，', 1)[0].rstrip('。').split(' 与 '):
                    require((ROOT / path).is_file(), f'第 {i} 页资料缺失 {path}')
            if i in FIGURE_PAGES:
                require(len(slide.findall('.//{*}cxnSp')) >= 4, f'第 {i} 页缺少可编辑关系线')
            table = slide.find('.//{*}tbl')
            if table is not None:
                tables[i] = [[xml_text(c) for c in row.findall('{*}tc')]
                             for row in table.findall('{*}tr')]
    require(set(tables) == {24, 26, 30}, '三张原生表格所在页不符')
    with ZipFile(folder / REPORT) as book:
        doc = ET.fromstring(book.read('word/document.xml'))
        contents = xml_text(doc)
        require(len(doc.findall('.//{*}drawing')) == 9, '说明书图示数量不符')
        word = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'
        headers = [style for style in doc.iter(word + 'pStyle')
                   if style.get(word + 'val') == 'Heading1']
        require(len(headers) == 24, '说明书章节不全')
        rows = [xml_text(tr.find('{*}tc')) for tr in doc.iterfind('.//{*}tr')]
        for part in ('需求', '设计'):
            require(all(f'{part} {i:02d}' in rows for i in range(1, 11)), f'{part}检查项不全')
        for prefix, count in [('US', 8), ('TC', 14), ('REQ-', 15)]:
            require(all(f'{prefix}{i:02d}' in contents for i in range(1, count+1)), f'{prefix} 追踪遗漏')
    return tables, contents


def project_descriptions() -> dict[str, list[str]]:
    """Match the saved walkthrough with the published first runs and follow-ups."""
    spec = (ROOT / 'specs' / 'P08D-6-网页项目测试.md').read_text(encoding='utf-8-sig')
    descriptions = {}
    for line in spec.splitlines():
        if line.startswith('|') and '?task=' in line:
            project, link, category, first, follow_up = line.strip('|').replace(chr(96), '').split('|')
            key = link.split('?task=', 1)[1].split(')', 1)[0]
            require(key not in descriptions, f'项目明细重复 {key}')
            descriptions[key] = [project, category, first, follow_up]
    return descriptions


def verify_results(tables: dict, data: dict, report: str) -> None:
    catalog = evidence('p08c4-case-catalog')['cases']
    batch = evidence('p08c6-verification')['cases']
    require(len(batch) == len(catalog) == len(data['nine']) == 9, '九例数量不符')
    for old, case, item in zip(catalog, batch, data['nine'], strict=True):
        key = case['case_id']
        require(key == old['case_id'] == item['key'] and case['web_task_id'].startswith(item['code'])
                and len(item['code']) == 8 and item['code'] in report
                and old['counts']['final'] == item['hist'] and old['task_id'][:8] == item['hid']
                and case['status'] == 'verified' and case['attempts'] == 1, f'{key} 编号或批次不符')
        for name, origin in [('group', 'category'), ('name', 'title'), ('fn', 'function'),
                             ('demo', 'example'), ('observed', 'observed'), ('expected', 'expected')]:
            require(item[name] == old[origin], f'{key} 案例说明不符 {origin}')
        for name, origin in [('visible', 'visible'), ('hold', 'holdout'), ('count', 'final'),
                             ('error', 'failed_before'), ('ori', 'original'), ('gen', 'generated')]:
            require(item[name] == case[origin], f'{key} 的 {origin} 不符')
    require(len(tables[24]) == 5 and len(data['review']) == 1, '九例汇总或反例缺失')
    for j, row in enumerate(tables[24][1:]):
        subset = batch[3*j:3*j+3] if j < 3 else batch
        fields = ('failed_before', 'visible', 'holdout', 'final')
        require(row[1] == f'{len(subset)}/{len(subset)}'
                and [int(x) for x in row[2:]] == [sum(c[k] for c in subset) for k in fields],
                f'第 24 页统计有误 {row[0]}')
    v2 = evidence('p08b-v2-06-metrics')
    for method, row in zip(METHODS, tables[26][1:], strict=True):
        stats = v2['groups'][method]
        fields = ('detected', 'technical_verified', 'semantic_confirmed')
        require(row == [method, *(f"{stats[x]}/{stats['planned']}" for x in fields)],
                f'第 26 页 {method} 统计有误')
    unique = sum(any(r['semantic_confirmed'].values()) for r in v2['tasks'])
    require(f"{unique}/{len(v2['tasks'])}" in report, '正式实验去重计数不符')
    rejection = data['review'][0]
    reviews = evidence('p08b-v2-06-semantic-reviews')
    matching = [p for p in reviews['patches'] if p['slot_id'] == rejection['key'] and p['is_last_attempt']]
    require(len(matching) == 1 and matching[0]['technical_slot_status'] == 'verified'
            and any(x['review_key'] == matching[0]['review_key'] and x['status'] == 'rejected'
                    and x['notes'] == rejection['note'] for x in reviews['groups']), '语义反例不匹配')
    later = evidence('p08d4-recheck')['summary']
    require((later['primary_verified'], later['supplement_verified'], later['replayed']) == (7, 4, 11),
            '定向复测发生变化，请复核第 28 页')
    require('人工误报率为 0%（0/84）' in report
            and '两名项目成员各自独立复核全部 84 条正式告警并签署' in report
            and '均判定误报 0 条' in report, '说明书第 21 章人工误报率或签署结论不符')
    runs = evidence('p08d6-web-runs')
    records = {r['job']['case_id']: r['job'] for r in runs['records']}
    extra = {r['job']['case_id']: r['job'] for r in runs['rechecks']}
    descriptions = project_descriptions()
    require(len(records) == len(data['projects']) == 30 and len(extra) == 3
            and {i['key'] for i in data['projects']} == records.keys() == descriptions.keys(),
            '网页任务集不符')
    counts = Counter()
    for item in data['projects']:
        key = item['key']
        job = records[key]
        result = job['result']
        project = result['project']['id']
        status = ('通过' if result['status'] == 'verified' else
                  '中断' if result['stages'][-1]['exit_code'] == 125 else '拦截')
        require(item['status'] == status and item['code'] == job['id'][:8]
                and project == item['group'].lower() and item['fn'] == result['task']['qualified_name'],
                f'项目结果不符 {key}')
        require((key in extra) == ('recheck' in item) and (key not in extra or
                item['other'] == extra[key]['id'][:8]), f'单独补测不符 {key}')
        require([item['group'], item['category'], item['result'], item.get('recheck', '—')]
                == descriptions[key], f'首次记录或补测说明不符 {key}')
        task = result['task']
        require(item['tag'] == result['project']['tag'] and item['demo'] == task['example']
                and item['info'] == task['explanation'] and item['path'] == task['path']
                and item['line'] == task['line'], f'项目版本、源码位置或示例不符 {key}')
        if job['id'].startswith('c11b6ddb'):
            patch = '\n'.join(line[0] + ' ' + line[1:].strip()
                              for line in result['patch_diff'].splitlines()
                              if line.startswith(('- ', '+ ')))
            require(item['patch'] == patch and item['rationale'] == result['rationale']
                    and item['diagnosis'] == result['diagnosis'], f'补丁或模型说明不符 {key}')
        counts[project, status] += 1
        counts['合计', status] += 1
    require([r[0] for r in tables[30][1:]] ==
            ['Click', 'Jinja', 'ItsDangerous', 'MarkupSafe', 'dateutil', '合计'], '项目表顺序不符')
    for project, *values in tables[30][1:]:
        require(list(map(int, values)) == [counts[project.lower(), k] for k in ('通过', '拦截', '中断')],
                f'第 30 页统计有误 {project}')


def audit(folder: Path = MATERIALS) -> None:
    inventory(folder)
    check_member_summary(folder)
    dataset = read_viewer(folder)
    tables, report = check_documents(folder, dataset)
    verify_results(tables, dataset, report)


if __name__ == '__main__':
    try:
        audit()
    except (ValueError, TypeError, BadZipFile, KeyError, IndexError, OSError, ET.ParseError) as exc:
        raise SystemExit(f'汇报校验失败。{exc}') from exc
    print('P08D-7 核对通过。26 个文件，39 页主稿、讲稿和离线演示，9 张设计图，20 项课程要求。')
    print('三类九例、V2 四组结果、五项目 30 条首次记录和 3 条补测与交付包一致。')
    print('双人复核汇总与交付包一致。84 条正式告警，人工误报率为 0%（0/84）。')
