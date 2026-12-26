"""旧脚本替代审计（Python 3.12，仅标准库，无联网、导入业务模块或执行探针）。

用法：python3.12 -m replacement_audit --out audit-output
可选 --project-root 指定含 evidence/ 的项目根；默认取本包父目录。

输入契约
========
evidence/coverage.csv、pending.csv 使用原盘点字段；pending.csv 必须恰好
347 条数据记录，且原始字节 SHA-256 等于 PENDING_SHA256。人工 lines 指的是
CSV 记录起始物理行号（表头为第 1 行），不允许引用多行字段的续行。
coverage.commands.csv 必须恰好 149 条唯一命令，mode 为 R/P/W。
review347.tsv 列必须为 lines,commands,boundary。lines 如 2-3,5；每条 pending
记录恰好被引用一次。commands 为分号分隔的精确二词命令，或单独 '-'。
boundary 必填，记录旧逻辑、排除依据与剩余缺口，不能用静态命中替代复核。
probes.jsonl 每行且仅含 command,status,verified,check,reason；149 命令各一条。
live.jsonl 每行且仅含 command,status,check；允许同命令多条，不要求覆盖。
两种 JSONL 不允许空行、重复 JSON 键、非有限数字或未知命令。
status 可用 ok/preview/partial/blocked/pending/failed/skipped/error/
parameter_error/argument_error/usage_error；错误状态不能 verified=true；
只有 ok/preview 可 verified=true；非成功探针必须写缺口 reason。
check 必须是具体中文说明（至少四个非空字符且包含中文），不可空泛标记。

输出
====
reviewed347.csv 每个文件身份一行，保留全部 pending 起始行号、命令、边界，
逐命令附原样探针和提交的真实记录。all.csv 保留未被人工替代的原 coverage 行，
人工替代项按文件命令展开。额外字段 audit_* 不覆盖原静态证据。
summary.json 给出计数、结论、输入摘要和限制；所有 production 固定未验证。
输入不完整或不一致时抛 ValueError，CLI 返回 2，不生成新的报告。

结论仅描述输入记录：排除、预览/阻断、离线样本、只读样本、缺口。
只读样本要求 R、verified=true、probe.status=ok 且有 live.status=ok；
live 有非 ok 记录时降为缺口；这些记录由监工提供，本工具不独立证明其真实性。
P/W 永远最多为预览/阻断，不据 live 宣称生产写入通过。
静态映射不得作为替代成功依据；样本不证明整脚本等价或完整行为覆盖。
无任何输入源时直接报错，不伪造探针，不回退到硬编码结果。

验收说明
========
本包按交付限制仅有 __init__.py 与 __main__.py，不附自测文件。未在此运行
测试或读取项目证据。建议监工用临时目录验证冻结哈希不符、漏/重行号、重复
命令、未知状态、参数错误伪通过、跨文件身份漂移、多行 CSV、排除混用命令、
live 部分失败以及 P/W 不升级结论。audit() 的 expected_pending_sha256、
expected_pending_count、expected_command_count 仅供合成数据测试注入；CLI
没有绕过冻结基线的开关。输出只写指定目录，不改任何输入或其他包。
"""

from collections import Counter, defaultdict
import csv
import hashlib
import io
import json
from pathlib import Path
import re

PENDING_SHA256 = 'be2b373751ad7819af6f5d5f2ef9885794832d7a1fefe284591bed1d9f35dbf8'
COVERAGE_FIELDS = ('source,relative_path,sha256,duplicate_of,entry_kind,discovery,'
                   'action_id,command,mode,disposition,reason,evidence,confidence,'
                   'needs_review,mapping_status,change,content_summary,sample,'
                   'offline,readonly,production,gap').split(',')
COMMAND_FIELDS = 'action_id,command,mode,candidate_files,status,offline,readonly,production,gap'.split(',')
STATUSES = frozenset(('ok', 'preview', 'partial', 'blocked', 'pending', 'failed',
                      'skipped', 'error', 'parameter_error', 'argument_error', 'usage_error'))
AUDIT_FIELDS = ['audit_origin', 'audit_lines', 'audit_boundary', 'audit_probes',
                'audit_live', 'audit_results', 'audit_conclusion', 'audit_gap', 'audit_production']


def _fail(message):
    raise ValueError(message)


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            _fail('JSON 重复键: ' + key)
        result[key] = value
    return result


def _csv(raw, name, required, delimiter=',', exact=False):
    try:
        stream = io.StringIO(raw.decode('utf-8-sig'), newline='')
        reader = csv.reader(stream, delimiter=delimiter, strict=True)
        header = next(reader)
        if len(set(header)) != len(header) or not set(required) <= set(header):
            _fail(name + ': 表头缺字段或重复')
        if exact and set(header) != set(required):
            _fail(name + ': 表头必须严格匹配')
        if set(header) & set(AUDIT_FIELDS):
            _fail(name + ': 输入不得包含保留 audit 字段')
        records = []
        while True:
            start = reader.line_num + 1
            try:
                values = next(reader)
            except StopIteration:
                break
            if len(values) != len(header):
                _fail(f'{name}:{start}: 列数错误或空行')
            records.append((start, dict(zip(header, values))))
        return header, records
    except (UnicodeError, csv.Error, StopIteration) as exc:
        raise ValueError(name + ': CSV 编码或格式错误') from exc


def _identity(row):
    source, path, sha = (row[k] for k in ('source', 'relative_path', 'sha256'))
    if not source or not path or Path(path).is_absolute() or '..' in Path(path).parts:
        _fail('无效文件身份: source/relative_path')
    if sha and not re.fullmatch('[0-9a-f]{64}', sha):
        _fail('无效文件身份: sha256')
    return source, path, sha


def _command(value):
    return isinstance(value, str) and re.fullmatch(r'[a-z][a-z0-9-]* [a-z][a-z0-9-]*', value) is not None


def _check(value):
    return (isinstance(value, str) and len(value.strip()) >= 4
            and re.search(r'[\u3400-\u9fff]', value) is not None)


def _jsonl(raw, name, commands, probe=False):
    result = defaultdict(list)
    try:
        text = raw.decode('utf-8-sig')
    except UnicodeError as exc:
        raise ValueError(name + ': 必须 UTF-8') from exc
    fields = {'command', 'status', 'check'} | ({'verified', 'reason'} if probe else set())
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            _fail(f'{name}:{number}: 不允许空行')
        try:
            obj = json.loads(line, object_pairs_hook=_object,
                             parse_constant=lambda value: _fail('非法 JSON 数值'))
        except (ValueError, TypeError) as exc:
            raise ValueError(f'{name}:{number}: 非法 JSON: {exc}') from exc
        if not isinstance(obj, dict) or set(obj) != fields:
            _fail(f'{name}:{number}: JSON 字段不匹配')
        cmd, status = obj['command'], obj['status']
        if not isinstance(cmd, str) or cmd not in commands:
            _fail(f'{name}:{number}: 未知命令')
        if not isinstance(status, str) or status not in STATUSES or not _check(obj['check']):
            _fail(f'{name}:{number}: 状态或中文具体核验内容不合法')
        if probe:
            if type(obj['verified']) is not bool or not isinstance(obj['reason'], str):
                _fail(f'{name}:{number}: verified/reason 类型错误')
            parameter_error = any(marker in (obj['check'] + ' ' + obj['reason']).lower()
                                  for marker in ('参数错误', '参数校验失败', '缺少必填',
                                                 'argument error', 'parameter error',
                                                 'invalid argument'))
            if obj['verified'] and (status not in {'ok', 'preview'} or parameter_error):
                _fail(f'{name}:{number}: 参数错误或非成功状态禁止 verified=true')
            if not obj['verified'] and not obj['reason'].strip():
                _fail(f'{name}:{number}: 必须说明缺口')
            if result[cmd]:
                _fail(f'{name}:{number}: 重复命令探针')
        result[cmd].append(obj)
    if probe and set(result) != set(commands):
        _fail(name + ': 探针命令覆盖不完整: ' + ','.join(sorted(set(commands) - set(result))))
    return dict(result)


def _lines(value):
    result = []
    for token in value.split(','):
        if not re.fullmatch(r'[1-9][0-9]*(?:-[1-9][0-9]*)?', token):
            _fail('review347.tsv: lines 格式错误')
        bounds = [int(v) for v in token.split('-')]
        low, high = bounds[0], bounds[-1]
        if high < low or high - low > 100000:
            _fail('review347.tsv: 行号范围错误')
        result.extend(range(low, high + 1))
    return result


def _assessment(command, commands, probes, live):
    if command == '-':
        return '排除', '仅按人工边界排除；不是业务替代通过'
    probe = probes[command][0]
    mode = commands[command]['mode']
    actual = live.get(command, [])
    if not probe['verified']:
        return '缺口', probe['reason'] or '探针未核实'
    if mode in {'P', 'W'}:
        return '预览/阻断', probe['reason'] or '仅预览或安全边界样本；生产写入未验证'
    if probe['status'] != 'ok':
        return '缺口', probe['reason'] or '只读探针未成功'
    if any(record['status'] != 'ok' for record in actual):
        return '缺口', '真实记录含非成功结果，保留全部记录，不以成功记录覆盖'
    if actual:
        return '只读样本', '仅输入记录中的只读样本；未证明旧脚本全部行为'
    return '离线样本', '缺少真实只读记录；离线探针不代表平台实测'


def _combine(values):
    unique = set(values)
    if '缺口' in unique:
        return '缺口'
    if '离线样本' in unique:
        return '离线样本'
    if '预览/阻断' in unique:
        return '预览/阻断'
    if '只读样本' in unique:
        return '只读样本'
    return '排除'


def audit(project_root, *, expected_pending_sha256=PENDING_SHA256,
          expected_pending_count=347, expected_command_count=149):
    """纯本地读入、校验并构造报告，不写文件；返回 reports 字典。"""
    root = Path(project_root)
    names = ['coverage.csv', 'pending.csv', 'coverage.commands.csv',
             'review347.tsv', 'probes.jsonl', 'live.jsonl']
    raw = {name: (root / 'evidence' / name).read_bytes() for name in names}
    digests = {name: hashlib.sha256(value).hexdigest() for name, value in raw.items()}
    if digests['pending.csv'] != expected_pending_sha256:
        _fail('pending.csv: 冻结 SHA-256 不匹配')
    header, coverage = _csv(raw['coverage.csv'], 'coverage.csv', COVERAGE_FIELDS)
    _, pending = _csv(raw['pending.csv'], 'pending.csv', COVERAGE_FIELDS)
    _, command_rows = _csv(raw['coverage.commands.csv'], 'coverage.commands.csv', COMMAND_FIELDS)
    if len(pending) != expected_pending_count:
        _fail('pending.csv: 数据记录数错误')
    if len(command_rows) != expected_command_count:
        _fail('coverage.commands.csv: 命令数量错误')
    commands = {}
    for _, row in command_rows:
        cmd = row['command']
        if not _command(cmd) or cmd in commands or row['mode'] not in {'R', 'P', 'W'} or not row['action_id']:
            _fail('coverage.commands.csv: 非法或重复命令/权限/动作 ID')
        commands[cmd] = row
    # Compare identities and multiplicities, not just a set of file paths.
    coverage_counts = Counter(_identity(row) for _, row in coverage)
    pending_counts = Counter(_identity(row) for _, row in pending)
    if pending_counts - coverage_counts:
        _fail('pending.csv: 文件身份或出现次数与 coverage.csv 不一致')
    # Reject different hashes for the same source/path, including empty-vs-present hashes.
    path_hashes = defaultdict(set)
    for _, row in coverage + pending:
        key = _identity(row)
        path_hashes[key[:2]].add(key[2])
    if any(len(hashes) != 1 for hashes in path_hashes.values()):
        _fail('coverage/pending: 同一路径身份哈希漂移')
    for _, row in coverage:
        cmd = row['command']
        if cmd and (cmd not in commands or row['mode'] != commands[cmd]['mode']
                    or row['action_id'] != commands[cmd]['action_id']):
            _fail('coverage.csv: 命令/动作 ID/权限与命令表不一致')
    probes = _jsonl(raw['probes.jsonl'], 'probes.jsonl', commands, True)
    live = _jsonl(raw['live.jsonl'], 'live.jsonl', commands)
    _, reviews = _csv(raw['review347.tsv'], 'review347.tsv',
                      ['lines', 'commands', 'boundary'], '\t', exact=True)
    pending_by_line = dict(pending)
    assigned = {}
    for _, row in reviews:
        if not row['boundary'].strip():
            _fail('review347.tsv: boundary 必填')
        selected = row['commands'].split(';')
        if (not selected or len(set(selected)) != len(selected)
                or ('-' in selected and selected != ['-'])
                or any(cmd != '-' and cmd not in commands for cmd in selected)):
            _fail('review347.tsv: 命令不精确、重复、未知或排除混用')
        for line in _lines(row['lines']):
            if line not in pending_by_line or line in assigned:
                _fail(f'review347.tsv: 未知/续行/重复 pending 行号 {line}')
            assigned[line] = (selected, row['boundary'])
    if set(assigned) != set(pending_by_line):
        _fail('review347.tsv: pending 行号未完整覆盖')

    def annotation(selected, line_numbers, boundaries, origin):
        assessments = [_assessment(cmd, commands, probes, live) for cmd in selected]
        return {
            'audit_origin': origin,
            'audit_lines': ','.join(map(str, sorted(line_numbers))),
            'audit_boundary': _json(boundaries),
            'audit_probes': _json({cmd: probes[cmd][0] for cmd in selected if cmd != '-'}),
            'audit_live': _json({cmd: live.get(cmd, []) for cmd in selected if cmd != '-'}),
            'audit_results': _json({cmd: {'conclusion': result[0], 'gap': result[1]}
                                    for cmd, result in zip(selected, assessments)}),
            'audit_conclusion': _combine(item[0] for item in assessments),
            'audit_gap': _json(dict(zip(selected, (item[1] for item in assessments)))),
            'audit_production': '未验证',
        }

    groups = {}
    for line, row in pending:
        key = _identity(row)
        group = groups.setdefault(key, {'row': row, 'lines': [], 'selected': [], 'boundaries': []})
        selected, boundary = assigned[line]
        group['lines'].append(line)
        for cmd in selected:
            if cmd not in group['selected']:
                group['selected'].append(cmd)
        group['boundaries'].append({'line': line, 'commands': selected, 'boundary': boundary})
    reviewed, replacements = [], []
    for key, group in groups.items():
        selected = group['selected']
        if '-' in selected and len(selected) != 1:
            _fail('同一文件人工复核既排除又映射命令，必须统一边界')
        base = dict(group['row'])
        base.update(command=';'.join(selected),
                    action_id=';'.join(commands[c]['action_id'] for c in selected if c != '-'),
                    mode=';'.join(commands[c]['mode'] for c in selected if c != '-'))
        base.update(annotation(selected, group['lines'], group['boundaries'], 'manual-review'))
        base.update(offline='见 audit_probes', readonly='见 audit_live', production='未验证',
                    gap=base['audit_gap'], confidence='manual-boundary-only',
                    mapping_status='manual-reviewed')
        reviewed.append(base)
        for cmd in selected:
            item = dict(base)
            if cmd == '-':
                item.update(command='-', action_id='', mode='', disposition='明确排除')
            else:
                item.update(command=cmd, action_id=commands[cmd]['action_id'], mode=commands[cmd]['mode'],
                            disposition='人工映射待核')
            item.update(annotation([cmd], group['lines'],
                                   [b for b in group['boundaries'] if cmd in b['commands']], 'manual-review'))
            # Clear inherited static outcome fields; retain original clues explicitly in evidence.
            item.update(mapping_status='manual-reviewed', confidence='manual-boundary-only',
                        reason='人工边界映射不证明整脚本替代', offline='见 audit_probes',
                        readonly='见 audit_live', production='未验证', gap=item['audit_gap'])
            replacements.append(item)
    # Remove only the exact pending occurrences; preserve unrelated original rows of the same file.
    signatures = Counter(tuple(row.get(field, '') for field in COVERAGE_FIELDS) for _, row in pending)
    all_rows = []
    for _, row in coverage:
        signature = tuple(row.get(field, '') for field in COVERAGE_FIELDS)
        if signatures[signature]:
            signatures[signature] -= 1
            continue
        item = dict(row)
        selected = [row['command']] if row['command'] else []
        if selected:
            item.update(annotation(selected, [], [], 'static-clue-only'))
            item['audit_conclusion'] = '缺口'
            item['audit_gap'] = '静态映射仅是线索；即使命令有样本也未人工核实本文件旧边界'
        else:
            item.update({field: '' for field in AUDIT_FIELDS})
            item.update(audit_origin='static-clue-only', audit_conclusion='缺口',
                        audit_gap='未人工核实本文件边界，不能据静态排除判通过', audit_production='未验证')
        all_rows.append(item)
    if any(signatures.values()):
        _fail('pending.csv: 原始记录与 coverage.csv 不逐行一致（身份相同但字段漂移）')
    all_rows.extend(replacements)
    summary = {
        'status': 'partial', 'pending_records': len(pending), 'reviewed_files': len(reviewed),
        'coverage_rows': len(coverage), 'all_rows': len(all_rows),
        'commands': len(commands), 'probe_records': sum(map(len, probes.values())),
        'verified_probe_records': sum(v[0]['verified'] for v in probes.values()),
        'live_records': sum(map(len, live.values())), 'live_commands': len(live),
        'reviewed_conclusions': dict(Counter(row['audit_conclusion'] for row in reviewed)),
        'all_conclusions': dict(Counter(row['audit_conclusion'] for row in all_rows)),
        'production': '未验证', 'input_sha256': digests,
        'command_results': {cmd: {'conclusion': _assessment(cmd, commands, probes, live)[0],
                                   'gap': _assessment(cmd, commands, probes, live)[1],
                                   'probe': probes[cmd][0], 'live': live.get(cmd, [])}
                            for cmd in commands},
        'limitations': ['静态匹配仅为线索', '实测记录由监工提供，工具不独立认证来源',
                        '样本不是整脚本等价证据', '不执行联网、付费、外发或生产写入',
                        '排除依据与旧边界仍需人工负责', '生产写入一律未验证'],
    }
    return {'fields': header + AUDIT_FIELDS, 'reviewed347.csv': reviewed,
            'all.csv': all_rows, 'summary.json': summary}


def write_reports(reports, out, *, project_root):
    """写三个报告；拒绝覆盖 evidence 输入或包源码目录。"""
    target = Path(out).resolve()
    evidence = (Path(project_root) / 'evidence').resolve()
    package = Path(__file__).resolve().parent
    if target == evidence or evidence in target.parents or target == package or package in target.parents:
        _fail('输出目录不可位于 evidence 或 replacement_audit 包内')
    names = ['reviewed347.csv', 'all.csv', 'summary.json']
    for name in names:
        destination = target / name
        if destination.is_symlink() or (destination.exists() and not destination.is_file()):
            _fail('输出文件不可为符号链接或非普通文件')
    target.mkdir(parents=True, exist_ok=True)
    for name in names[:2]:
        with (target / name).open('w', encoding='utf-8', newline='') as stream:
            writer = csv.DictWriter(stream, fieldnames=reports['fields'], extrasaction='raise')
            writer.writeheader()
            writer.writerows(reports[name])
    (target / 'summary.json').write_text(_json(reports['summary.json']) + '\n', encoding='utf-8')


__all__ = ['audit', 'write_reports']
