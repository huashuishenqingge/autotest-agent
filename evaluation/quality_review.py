"""Prepare a human review of alerts, separate from the historical patch reviews."""
import ast
from collections import Counter

from evaluation.quality import fingerprint, hits, observations, references
from evaluation.quality_receipts import frozen_evaluator, identity

REVIEW_SCHEMA = 'p08d5-human-review-v1'
QUEUES = ('alert', 'blocked', 'exception')
VERDICTS = ('supported', 'false_alarm', 'uncertain', 'excluded')

# Explanatory notes for the fixed injected tasks. The original English requirement stays visible.
GOALS = {
    'dateutil_relativedelta___add': '显式设置 hour=0 时应把小时改为零，省略时才保留原小时。',
    'dateutil_relativedelta___eq': '没写星期序号时，比较结果应与写了 +1 相同。核对相等性，不要求内部存储为 1。',
    'dateutil_relativedelta__fix': '相对秒数达到 60 时应进位为 1 分钟，剩余 0 秒。',
    'itsdangerous_serializer_iter_unsigners': '显式空盐值应覆盖默认值。只有 None 表示沿用配置。',
    'itsdangerous_signer_derive_key': '在 none 模式下，显式空字节串应原样保留，省略参数时才使用默认值。',
    'jinja_do_striptags': '当对象支持 __html__ 时，应对该接口返回的文本去除标签。',
    'markupsafe_markup___add': 'Markup 与不支持的整数做拼接时，应引发 TypeError。',
    'markupsafe_markup___getitem': '下标 0 应取出首字符，并保留 Markup 类型。',
    'markupsafe_markup___html_format': 'HTML 格式化接口遇到非空格式说明时，应明确引发 ValueError。',
    'markupsafe_markup_split': 'maxsplit=0 遵循字符串的分割语义。还要区分是否显式给了分隔符。',
    'v2_click_datetime_convert': '输入已经是 datetime 时，转换后仍应是 datetime。',
    'v2_click_pacifyflushwrapper_flush': '刷新时应吞掉 EPIPE，其他系统错误仍应向上传播。',
    'v2_click_stringparamtype_convert': '即使输入字节需要替代解码，字符串转换仍应返回 str。',
    'v2_click_uuidparametertype_convert': '输入已经是 UUID 时，转换后仍应是 UUID。',
    'v2_dateutil_rrulebase_xafter': '最大数量为零时，不应产生任何递推日期。',
    'v2_jinja_do_dictsort': '排序依据既非 key 也非 value 时，应引发 FilterArgumentError。',
    'v2_jinja_do_round': '舍入方式不受支持时，应引发 FilterArgumentError。',
    'v2_jinja_do_truncate': '允许余量为零且文本恰好达到指定长度时，应保留原文。',
    'v2_jinja_sync_do_sum': '属性下标为 0 表示选中第一个元素，不能忽略这个下标。',
    'v2_markupsafe_markup_escape': '在 Markup 的子类上调用 escape 时，应保留该子类的类型。',
    'v2_markupsafe_markup_format_map': 'format_map 应返回 Markup，保留结果的类型。',
    'v3_click_textwrapper__handle_long_word': '允许拆长单词且行宽为 1 时，每行最多应有一个字符。',
    'v3_click_textwrapper_indent_only': '原样段落的第二行应使用续行缩进。',
    'v3_itsdangerous_signer_verify_signature': '格式错误的输入应被现有验证接口拒绝。',
    'v3_jinja_do_indent': '默认参数下，空字符串的首行与空行不应被添加空格。',
    'v4_dateutil_parsererror___str': '格式参数不匹配时，异常仍应按标准异常协议转为可打印的文本。',
    'v5_itsdangerous_hmacalgorithm_get_signature': '对空消息调用标准接口时，结果应与标准库对同一输入的结果一致。',
    'v5_itsdangerous_signer_get_signature': '空消息的返回值应符合该库约定的编码格式，核对标准接口的兼容性。',
    'v6_dateutil_validate_fromutc_inputs': '输入时间的时区与当前对象不一致时，应引发 ValueError。',
    'v6_itsdangerous_badheader___init': 'BadHeader 应保留传入的原异常对象，供诊断时使用。',
}

ASSISTED = 'p08d5-assistant-review-v1'
REVIEW_DIGEST = 'ebfadde1c0f31e194250fd3ba89e57322a4caa05d10594f2894051aefb3dd812'
CAUSES = {'requirement_assertion': 'supported', 'requirement_exception': 'supported',
          'test_usage': 'false_alarm', 'wrong_expectation': 'false_alarm', 'outside_scope': 'uncertain'}


def review_group(suite):
    row = suite.row
    if suite.original['failure_kind'] is not None:
        return 'blocked'
    if suite.number != len(row['generation_rounds']):
        return None
    if row['repair'] is not None:
        return 'alert'
    if row['status'] == 'generation_execution_failed':
        return 'exception'
    return None


def review_queue(data, evidence):
    items = []
    for suite in references(data):
        group = review_group(suite)
        if group is None:
            continue
        row = suite.row
        entry = evidence['sets'][suite.key]
        task = data.tasks[row['task_id']]
        ref, mutant = entry['reference'][0], entry['mutant']
        a = evidence['outcomes'][ref['generated_sha256']]
        m = evidence['outcomes'][mutant['generated_sha256']] if mutant else []
        failures = [node for node in (m or a) if node[2] not in ('pass', 'skipped')]
        counts = observations(m or a)
        binding = identity(suite, data)
        key = fingerprint([binding, group, row['result_sha256'], ref, mutant, task['requirements']])
        items.append(dict(binding, id=suite.key, review_key=key, queue=group,
                          target=task['target'], requirement=' '.join(task['requirements']),
                          goal=GOALS[row['task_id']], examples=(mutant or ref)['examples'],
                          failures=failures, counts=dict(counts), hits=len(hits(a, m)),
                          ref_counts=dict(observations(a)), ref_id=ref['run_id'],
                          mutant_id=mutant['run_id'] if mutant else None,
                          tests=[{k: f[k] for k in ('round', 'path', 'content')} for f in suite.files]))
    if (len({i['slot_id'] for i in items}) != len(items)
            or len({i['review_key'] for i in items}) != len(items)
            or Counter(i['queue'] for i in items) != {'alert': 84, 'blocked': 50, 'exception': 11}):
        raise ValueError('Incomplete human review population')
    return sorted(items, key=lambda x: (QUEUES.index(x['queue']), -bool(x['counts'].get('exception')),
                                        bool(x['counts'].get('assertion')), x['id']))


def source(queue):
    return fingerprint(sorted(item['review_key'] for item in queue))


def human_summary(queue, documents):
    """Reject stale, duplicate and incomplete reviews, including across teammates."""
    population = {item['review_key']: item for item in queue}
    votes = {}
    for document in documents:
        if (document.get('schema') != REVIEW_SCHEMA or document.get('source') != source(queue)
                or not isinstance(document.get('items'), list)):
            raise ValueError('Review package is not bound to this campaign')
        for item in document['items']:
            key = item.get('review_key')
            if (key not in population or key in votes or item.get('verdict') not in VERDICTS
                    or not all(isinstance(item.get(k), str) and item[k].strip() and len(item[k]) <= n
                               for k, n in [('reviewer', 80), ('reason', 1200)])):
                raise ValueError('Missing, duplicate or invalid human review')
            votes[key] = item['verdict']

    return by_scope(queue, votes)


def by_scope(queue, votes):
    def tally(items):
        counts = Counter(votes.get(i['review_key'], 'pending') for i in items)
        judged = counts['false_alarm'] + counts['supported']
        return {'eligible': len(items), 'judged': judged, 'pending': counts['pending'],
                **{k: counts[k] for k in VERDICTS},
                'false_alarm_rate': counts['false_alarm'] / judged if judged else None}

    result = {}
    for category in QUEUES:
        items = [i for i in queue if i['queue'] == category]
        result[category] = tally(items)
        for field in ('project_id', 'group'):
            result[category]['by_' + field] = {
                k: tally([i for i in items if i[field] == k]) for k in sorted({i[field] for i in queue})}
    return result



def reviewed_document(data):
    document = data._read('evidence/p08d5-assisted-reviews.json')
    if fingerprint(document) != REVIEW_DIGEST:
        raise ValueError('Changed delegated judgment or review evidence')
    return document


def check_assessment(entry, item, reference, source_line):
    """Validate the witness and provenance, not the substantive judgment."""
    witness = item['witness']
    cause = item['cause']
    if (entry['review_key'] != item['review_key'] or entry['queue'] != item['queue']
            or item['source_line'] != source_line or not item['reason'].strip()
            or cause not in CAUSES or item['verdict'] != CAUSES[cause]
            or witness not in entry['failures'] or not 0 < len(item['message']) <= 180):
        raise ValueError('Stale or unsupported review')
    cls, name, status = witness
    expected = witness if entry['queue'] == 'blocked' else [cls, name, 'pass']
    if (expected not in reference
            or (cause == 'requirement_assertion' and status != 'assertion')
            or (cause == 'requirement_exception' and not status.startswith('exception:'))):
        raise ValueError('Witness does not support stated comparison')
    matches = [f for f in entry['tests'] if f['path'][:-3].replace('/', '.') == cls]
    if len(matches) != 1 or not any(
            isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.lineno == item['test_line']
            and node.name == name.split('[', 1)[0] for node in ast.walk(ast.parse(matches[0]['content']))):
        raise ValueError('Witness is not bound to the identified test function')


def display_examples(examples, item):
    cls, name, kind = item['witness']
    return {**examples, kind: [cls, name, item['message']]}


def assessed_queue(data, evidence):
    queue = review_queue(data, evidence)
    doc = reviewed_document(data)
    items = doc['items']
    if (doc['schema'] != ASSISTED or doc['reviewer'] != 'Codex' or doc['source'] != source(queue)
            or set(items) != {i['id'] for i in queue}):
        raise ValueError('Incomplete or mismatched delegated review')
    evaluator = frozen_evaluator(data)
    for entry in queue:
        key = entry['id']
        original = evidence['sets'][key]['reference'][0]
        reference = evidence['outcomes'][original['generated_sha256']]
        check_assessment(entry, items[key], reference, evaluator[entry['task_id']]['mutation']['line'])
        entry['assessment'] = items[key]
        entry['examples'] = display_examples(entry['examples'], items[key])
        entry['isolated_id'] = next((r['run_id'] for r in data.by_slot[entry['slot_id']]['execution_refs']
                                     if r['label'] == 'generated-only'), None)
    return queue


def assisted_summary(queue):
    """The only primary alert rate is for the formal alert population."""
    totals = by_scope(queue, {i['review_key']: i['assessment']['verdict'] for i in queue})
    for group in QUEUES:
        items = [i for i in queue if i['queue'] == group]
        totals[group]['tasks'] = len({i['task_id'] for i in items})
        totals[group]['causes'] = dict(Counter(i['assessment']['cause'] for i in items))
        if group != 'alert':
            for part in [totals[group], *totals[group]['by_group'].values(),
                         *totals[group]['by_project_id'].values()]:
                part.pop('false_alarm_rate')
    return totals
