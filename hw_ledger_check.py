#!/usr/bin/env python3
"""hw-ledger-check：危险废物产生单位台账离线自检。

读你自己导出或手记的危废管理台账（CSV），按 HJ 1259-2022 查缺项、容器当天入库、
出库对联单、贮存天数、年产生量分级和申报截止日，并把每个问题对上
《中华人民共和国生态环境法典》（2026-08-15 施行）第一千一百七十五条的项号和罚款区间。

只用 Python 3 标准库，不联网，不上传。结果不是法律意见，以所在地生态环境主管部门为准。
"""
import argparse
import csv
import datetime as dt
import io
import re
import sys
from collections import OrderedDict, defaultdict

__version__ = '0.1.0'

# ---------------------------------------------------------------- 法条（2026-12-11 亲核原文）
# 生态环境法典 第一千一百七十五条：十一项；罚款两档
FADIAN_1175 = OrderedDict([
    (1, '未设置危险废物识别标志'),
    (2, '未制定危险废物管理计划，或者未申报危险废物有关资料'),
    (3, '未建立危险废物管理台账并如实记录'),
    (4, '未按照国家规定和生态环境保护标准贮存、利用、处置危险废物，或者将危险废物混入非危险废物中贮存'),
    (5, '将危险废物提供或者委托给无许可证的单位或者其他生产经营者从事相关活动'),
    (6, '未经安全性处置，混合收集、贮存、运输、处置性质不相容的危险废物'),
    (7, '未填写、运行危险废物转移联单'),
    (8, '未经批准擅自转移危险废物'),
    (9, '将危险废物与旅客在同一运输工具上载运'),
    (10, '未经过消除污染处理，将收集、贮存、运输、利用、处置危险废物的场所、设施、设备和容器、包装物及其他物品转作他用'),
    (11, '未制定危险废物意外事故防范措施和应急预案'),
])
FINE_LOW = '5 万～20 万元；拒不改正的 20 万～100 万元'
FINE_HIGH = '20 万～200 万元'


def fadian_fine(item):
    return FINE_HIGH if item in (5, 8) else FINE_LOW


# 原《固体废物污染环境防治法》（2020）第一百一十二条，对照用（法典施行后已废止）
OLD_112 = {
    1: ('(一)未设置识别标志', '10 万～100 万元'),
    2: ('(二)未制定管理计划或未申报', '10 万～100 万元'),
    3: ('(十三)未建立台账并如实记录', '10 万～100 万元'),
    4: ('(六)未按标准贮存利用处置/混入非危废', '10 万～100 万元'),
    5: ('(四)交给无许可证单位', '处置费用 3～5 倍，不足 20 万按 20 万算（即至少 60 万）'),
    6: ('(七)混合不相容', '10 万～100 万元'),
    7: ('(五)未填写、运行转移联单', '10 万～100 万元'),
    8: ('(五)未经批准擅自转移', '10 万～100 万元'),
    9: ('(八)与旅客同载', '10 万～100 万元'),
    10: ('(九)未消除污染转作他用', '10 万～100 万元'),
    11: ('(十二)未制定事故防范和应急预案', '10 万～100 万元'),
}

# 地方对“产生单位”贮存期限的规定（国家层面法典第五百三十五条第三款的一年只管经营单位）
LOCAL_STORAGE = {
    '广东': (365, '《广东省固体废物污染环境防治条例》：产生单位确需临时贮存的，贮存期限不得超过一年，并向县级以上生态环境主管部门报告'),
    '浙江': (365, '《浙江省固体废物污染环境防治条例》第五十二条：产生单位贮存不得超过一年；确需延长的，期满前三十日内通过省固体废物治理系统变更管理计划'),
    '安徽': (365, '安徽省实施办法：产生易燃性或者反应性危险废物的单位，贮存不得超过一年（只管这两类，其他类别按环评/当地要求）'),
}

STAGES = ('产生', '入库', '出库', '自行利用处置', '委外')
STAGE_ALIAS = {
    '产生': '产生', '产废': '产生',
    '入库': '入库', '贮存': '入库',
    '出库': '出库',
    '自行利用处置': '自行利用处置', '自行利用': '自行利用处置', '自行处置': '自行利用处置', '自行利用/处置': '自行利用处置',
    '委外': '委外', '委外利用处置': '委外', '委外利用/处置': '委外', '转移': '委外', '外委': '委外',
}

# 统一字段名 -> 可接受的表头写法
FIELD_ALIAS = OrderedDict([
    ('stage', ['环节', '台账环节', '类型', 'stage']),
    ('batch', ['批次编码', '批次号', '批次', 'batch']),
    ('time', ['时间', '日期', '产生时间', '入库时间', '出库时间', '出厂时间', '处置时间', 'time', 'date']),
    ('name', ['危险废物名称', '危废名称', '废物名称', '名称', 'name']),
    ('cat', ['危险废物类别', '废物类别', '类别', 'category']),
    ('code', ['危险废物代码', '废物代码', '代码', 'code']),
    ('qty', ['数量', '产生量', '入库量', '出库量', '处置量', '委外量', '重量', 'qty']),
    ('unit', ['计量单位', '单位', 'unit']),
    ('cont', ['容器/包装编码', '容器编码', '包装编码', '容器码', 'container']),
    ('cont_type', ['容器/包装类型', '容器类型', '包装类型']),
    ('cont_n', ['容器/包装数量', '容器数量', '包装数量']),
    ('facility', ['设施编码', '产生设施编码', '贮存设施编码', '利用处置设施编码']),
    ('person', ['经办人', '产生部门经办人', '贮存部门经办人', '出库部门经办人', '运送部门经办人']),
    ('dest', ['去向', '流向']),
    ('ref', ['关联批次', '产生批次编码', '入库批次编码', '出库批次编码', '来源批次']),
    ('receiver', ['接收单位', '利用处置单位名称', '利用/处置单位名称', '接收单位名称']),
    ('license', ['许可证编号', '许可证编码', '经营许可证编号']),
    ('manifest', ['联单编号', '转移联单编号', '电子联单编号']),
    ('method', ['利用处置方式', '利用/处置方式', '处置方式']),
    ('label', ['标签二维码', '标签', '识别标志', '二维码']),
])

# HJ 1259-2022 6.3 各环节应记录内容（只查本工具能识别的字段）
REQUIRED = {
    '产生': ['batch', 'time', 'name', 'cat', 'code', 'qty', 'unit', 'cont', 'cont_type', 'cont_n', 'facility', 'person', 'dest'],
    '入库': ['batch', 'time', 'cont', 'cont_type', 'cont_n', 'name', 'cat', 'code', 'qty', 'unit', 'facility', 'person', 'ref'],
    '出库': ['batch', 'time', 'cont', 'cont_type', 'cont_n', 'name', 'cat', 'code', 'qty', 'unit', 'facility', 'person', 'ref', 'dest'],
    '自行利用处置': ['batch', 'time', 'cont', 'name', 'cat', 'code', 'qty', 'unit', 'facility', 'method', 'person', 'ref'],
    '委外': ['batch', 'time', 'cont', 'cont_type', 'cont_n', 'name', 'cat', 'code', 'qty', 'unit', 'method', 'receiver', 'ref'],  # 许可证、联单单独查
}
FIELD_CN = {
    'stage': '环节', 'batch': '批次编码', 'time': '时间', 'name': '危险废物名称', 'cat': '危险废物类别',
    'code': '危险废物代码', 'qty': '数量', 'unit': '计量单位', 'cont': '容器/包装编码', 'cont_type': '容器/包装类型',
    'cont_n': '容器/包装数量', 'facility': '设施编码', 'person': '经办人', 'dest': '去向', 'ref': '关联批次编码',
    'receiver': '接收单位', 'license': '许可证编号', 'manifest': '转移联单编号', 'method': '利用处置方式', 'label': '标签二维码',
}

UNIT_TO_T = {'t': 1.0, '吨': 1.0, 'kg': 0.001, '千克': 0.001, '公斤': 0.001, 'g': 1e-6, '克': 1e-6}
VOLUME_UNITS = {'l', '升', 'm3', 'm³', '立方米', '方', 'ml', '毫升'}
COUNT_UNITS = {'个', '只', '桶', '件', '支', '块', '袋'}

CODE_RE = re.compile(r'^(\d{3})-(\d{3})-(\d{2})$')
CAT_RE = re.compile(r'^HW\s*(\d{2})$', re.I)


# ---------------------------------------------------------------- 读表
def _norm_header(h):
    return re.sub(r'\s+', '', (h or '').strip().lstrip('﻿'))


def map_headers(headers):
    m = {}
    norm = [_norm_header(h) for h in headers]
    for key, alias in FIELD_ALIAS.items():
        for a in alias:
            a2 = _norm_header(a)
            for i, h in enumerate(norm):
                if h.lower() == a2.lower() and i not in m.values():
                    m[key] = i
                    break
            if key in m:
                break
    return m


def read_rows(path):
    with open(path, 'rb') as fh:
        raw = fh.read()
    for enc in ('utf-8-sig', 'gb18030'):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    rd = list(csv.reader(io.StringIO(text)))
    if not rd:
        return {}, []
    hm = map_headers(rd[0])
    rows = []
    for ln, r in enumerate(rd[1:], start=2):
        if not any(x.strip() for x in r):
            continue
        d = {'_line': ln}
        for k, i in hm.items():
            d[k] = r[i].strip() if i < len(r) else ''
        rows.append(d)
    return hm, rows


def parse_time(s):
    s = (s or '').strip().replace('/', '-').replace('.', '-')
    s = re.sub(r'[年月]', '-', s).replace('日', ' ').strip()
    for fmt in ('%Y-%m-%d %H:%M:%S', '%Y-%m-%d %H:%M', '%Y-%m-%d', '%Y%m%d'):
        try:
            return dt.datetime.strptime(s, fmt)
        except ValueError:
            continue
    return None


def to_tons(qty, unit):
    """返回 (吨数 or None, 问题说明 or '')"""
    try:
        q = float(str(qty).replace(',', ''))
    except (TypeError, ValueError):
        return None, '数量不是数字'
    u = (unit or '').strip().lower()
    if u in UNIT_TO_T:
        return q * UNIT_TO_T[u], ''
    if u in VOLUME_UNITS:
        return None, f'计量单位“{unit}”是体积，HJ 1259-2022 5.5.5 d) 要求折算成重量吨'
    if u in COUNT_UNITS:
        return None, f'计量单位“{unit}”是个数，HJ 1259-2022 要求同时折算成重量吨'
    if not u:
        return None, '没填计量单位'
    return None, f'看不懂的计量单位“{unit}”'


# ---------------------------------------------------------------- 检查
class Finding:
    def __init__(self, level, item, line, what, fix=''):
        self.level = level      # 高/中/低/提示
        self.item = item        # 法典 1175 项号，0 表示不直接对应
        self.line = line
        self.what = what
        self.fix = fix


def check_rows(rows, today, unit_type='产生', province='', licensed=None, hm=None):
    fs = []
    hm = hm or {}
    by_stage = defaultdict(list)
    for r in rows:
        st = STAGE_ALIAS.get(re.sub(r'\s+', '', r.get('stage', '')))
        r['_stage'] = st
        if not st:
            fs.append(Finding('中', 3, r['_line'], f'环节“{r.get("stage", "")}”认不出（应为 产生/入库/出库/自行利用处置/委外）', '按 HJ 1259 五个环节分别记'))
            continue
        by_stage[st].append(r)

    # 表头缺整列
    missing_cols = sorted({f for st in by_stage for f in REQUIRED[st] if f not in hm}, key=list(FIELD_CN).index)
    if missing_cols:
        fs.append(Finding('中', 3, 1, '表里没有这些列：' + '、'.join(FIELD_CN[c] for c in missing_cols),
                          'HJ 1259-2022 6.3 要求的记录内容，补列后逐条填'))

    # 逐条缺项、代码、单位
    for r in rows:
        st = r.get('_stage')
        if not st:
            continue
        empty = [FIELD_CN[f] for f in REQUIRED[st] if f in hm and not r.get(f)]
        if empty:
            fs.append(Finding('中', 3, r['_line'], f'{st}记录缺：' + '、'.join(empty), '补齐后才算“如实记录”'))
        code, cat = r.get('code', ''), r.get('cat', '')
        if code:
            m = CODE_RE.match(code)
            if not m:
                fs.append(Finding('中', 3, r['_line'], f'废物代码“{code}”格式不对（应像 900-214-08）', '按《国家危险废物名录》填 8 位代码'))
            elif cat:
                mc = CAT_RE.match(cat.replace(' ', ''))
                if mc and mc.group(1) != m.group(3):
                    fs.append(Finding('中', 3, r['_line'], f'类别 {cat} 和代码 {code} 末两位对不上', '代码末两位就是 HW 类别号'))
        if r.get('qty') or r.get('unit'):
            t, why = to_tons(r.get('qty'), r.get('unit'))
            r['_t'] = t
            if why:
                fs.append(Finding('低', 3, r['_line'], why, '体积按密度、个数按单件重量折成吨'))
        else:
            r['_t'] = None
        r['_dt'] = parse_time(r.get('time'))
        if r.get('time') and not r['_dt']:
            fs.append(Finding('低', 3, r['_line'], f'时间“{r.get("time")}”认不出', '用 2026-12-11 或 2026-12-11 09:30 格式'))
        if 'label' in hm and st in ('产生', '入库') and not r.get('label'):
            fs.append(Finding('中', 1, r['_line'], f'{st}记录没有标签二维码', '容器要贴 HJ 1276 识别标志，全国系统里取码'))

    # 产生 -> 入库：同一容器当天入库
    gen_by_cont = {}
    for r in by_stage['产生']:
        if r.get('cont'):
            gen_by_cont.setdefault(r['cont'], r)
    in_by_cont = {}
    for r in by_stage['入库']:
        if r.get('cont'):
            in_by_cont.setdefault(r['cont'], r)
    for cont, g in gen_by_cont.items():
        i = in_by_cont.get(cont)
        if not i:
            if g.get('_dt') and (today - g['_dt'].date()).days >= 1 and (g.get('dest') or '').find('自行') < 0:
                fs.append(Finding('中', 3, g['_line'], f'容器 {cont} 有产生记录，没有入库记录',
                                  '全国系统要求产生自然日当天称重、打码、入库（未装满的装满后再入库）'))
            continue
        if g.get('_dt') and i.get('_dt') and i['_dt'].date() != g['_dt'].date():
            gap = (i['_dt'].date() - g['_dt'].date()).days
            if gap > 0:
                fs.append(Finding('低', 3, i['_line'], f'容器 {cont} 产生后第 {gap} 天才入库',
                                  '全国系统要求产生自然日当天入库；如果是“装满后再入库”，产生时间应记装满那天'))
            else:
                fs.append(Finding('中', 3, i['_line'], f'容器 {cont} 入库时间早于产生时间', '时间记错了，按实际改'))

    # 入库 -> 出库/自行/委外：在库天数
    out_conts = {r.get('cont') for st in ('出库', '自行利用处置', '委外') for r in by_stage[st] if r.get('cont')}
    out_refs = {r.get('ref') for st in ('出库', '自行利用处置', '委外') for r in by_stage[st] if r.get('ref')}
    limit, basis = None, ''
    if unit_type == '经营':
        limit, basis = 365, '生态环境法典第五百三十五条第三款：经营单位贮存不得超过一年，确需延长报发证机关批准'
    elif province in LOCAL_STORAGE:
        limit, basis = LOCAL_STORAGE[province]
    for r in by_stage['入库']:
        if not r.get('_dt'):
            continue
        if (r.get('cont') and r['cont'] in out_conts) or (r.get('batch') and r['batch'] in out_refs):
            continue
        days = (today - r['_dt'].date()).days
        r['_days'] = days
        label = f'容器 {r.get("cont") or r.get("batch")}（{r.get("name", "")}）已在库 {days} 天'
        if limit:
            tail = '' if unit_type == '经营' else '（罚则按本省条例，不套法典第一千一百七十五条）'
            if days > limit:
                fs.append(Finding('高', 0, r['_line'], label + f'，超过 {limit} 天', basis + tail))
            elif province == '浙江' and unit_type != '经营' and days >= limit - 30:
                fs.append(Finding('中', 0, r['_line'], label + f'，离一年不到 30 天', basis + tail))
            elif days >= limit - 60:
                fs.append(Finding('提示', 0, r['_line'], label + f'，60 天内到 {limit} 天', basis))
        elif days > 365:
            fs.append(Finding('提示', 0, r['_line'], label + '，超过一年',
                              '国家层面一年上限只管经营单位（法典第五百三十五条），产生单位看环评批复贮存周期和本省条例'))

    # 出库量 > 入库量（按入库批次）
    in_t = defaultdict(float)
    for r in by_stage['入库']:
        if r.get('batch') and r.get('_t') is not None:
            in_t[r['batch']] += r['_t']
    out_t = defaultdict(float)
    out_line = {}
    for st in ('出库', '自行利用处置', '委外'):
        for r in by_stage[st]:
            if r.get('ref') in in_t and r.get('_t') is not None:
                out_t[r['ref']] += r['_t']
                out_line.setdefault(r['ref'], r['_line'])
    for b, t in out_t.items():
        if t > in_t[b] * 1.02 + 1e-9:
            fs.append(Finding('中', 3, out_line[b], f'入库批次 {b} 出库合计 {t:.3f} t，比入库 {in_t[b]:.3f} t 还多', '数量没对上，查称重和录入'))

    # 委外：联单、许可证
    lic_set = {x.strip().upper() for x in (licensed or []) if x.strip()}
    for r in by_stage['委外']:
        if not r.get('manifest'):
            fs.append(Finding('高', 7, r['_line'], f'委外 {r.get("batch", "")} 没有转移联单编号',
                              '法典第五百三十六条、转移管理办法第七条：通过国家系统填写运行电子联单（全国统一编号）'))
        lic = (r.get('license') or '').strip().upper()
        recv = r.get('receiver') or ''
        if not lic and '豁免' not in recv:
            fs.append(Finding('高', 5, r['_line'], f'委外给“{recv or "（没写）"}”没填经营许可证编号',
                              '交给无证单位按第一千一百七十五条第五项罚 20 万～200 万；豁免管理单位要在系统登记'))
        elif lic and lic_set and lic not in lic_set:
            fs.append(Finding('中', 5, r['_line'], f'许可证编号 {lic} 不在你提供的有效许可证清单里',
                              '去省厅“危险废物经营许可证”公示名单核对有效期和核准类别'))
    return fs


# ---------------------------------------------------------------- 分级与截止日
def classify(yearly, self_dispose=False, licensed_op=False):
    """yearly: {年份: 吨}。返回 (类别, 用于判定的年产生量, 说明)"""
    ys = sorted(yearly)
    if not ys:
        return None, 0.0, '台账里没有可换算成吨的产生记录'
    recent = ys[-3:]
    q = max(yearly[y] for y in recent)
    span = f'{recent[0]}' if len(recent) == 1 else f'{recent[0]}～{recent[-1]}'
    why = f'近 {len(recent)} 年（{span}）最大年产生量 {q:.3f} t'
    if len(ys) < 3:
        why += '（投运不满 3 年按投运期间最大量；不满 1 年按环评/排污许可证较大核算量，台账算不准）'
    if self_dispose:
        return '重点监管', q, why + '；有自行利用处置设施，直接按重点监管'
    if licensed_op:
        return '重点监管', q, why + '；持有危废经营许可证，直接按重点监管'
    if q >= 100:
        return '重点监管', q, why + ' ≥ 100 t'
    if q >= 10:
        return '简化管理', q, why + ' ≥ 10 t'
    return '登记管理', q, why + ' < 10 t'


WEEK = '一二三四五六日'


def _d(d):
    return f'{d.isoformat()}（周{WEEK[d.weekday()]}）'


def deadlines(cat, today, n=4):
    """返回接下来要做的申报/计划节点 [(日期, 事项)]。"""
    out = []
    y = today.year
    for yy in (y, y + 1):
        d = dt.date(yy, 3, 31)
        if d >= today:
            out.append((d, f'{yy} 年度危险废物管理计划在系统里填报备案（HJ 1259 5.2）'))
            out.append((d, f'{yy - 1} 年度申报（HJ 1259 7.2）'))
    if cat == '重点监管':
        d = dt.date(today.year, today.month, 15)
        for _ in range(n):
            if d >= today:
                prev = (d.replace(day=1) - dt.timedelta(days=1))
                out.append((d, f'{prev.year} 年 {prev.month} 月月度申报'))
            d = (d.replace(day=28) + dt.timedelta(days=4)).replace(day=15)
    elif cat == '简化管理':
        for yy in (y, y + 1):
            for m in (1, 4, 7, 10):
                d = dt.date(yy, m, 15)
                if d >= today:
                    q = (m - 1) // 3 or 4
                    qy = yy if m != 1 else yy - 1
                    out.append((d, f'{qy} 年第 {q} 季度申报'))
    out.sort()
    return out[: n + 2]


def yearly_generation(rows):
    """返回 ({年份: 吨}, 没法换算成吨而没算进去的产生记录条数)"""
    yt = defaultdict(float)
    skipped = 0
    for r in rows:
        if r.get('_stage') != '产生' or not r.get('_dt'):
            continue
        if r.get('_t') is None:
            skipped += 1
        else:
            yt[r['_dt'].year] += r['_t']
    return dict(yt), skipped


# ---------------------------------------------------------------- 报告
def render(path, rows, fs, today, cat_info, dls, unit_type, province):
    L = []
    L.append(f'# 危废台账自检报告：{path}')
    L.append('')
    L.append(f'- 检查日期：{today.isoformat()}；单位类型：{unit_type}单位' + (f'；省份：{province}' if province else ''))
    L.append(f'- 台账记录 {len(rows)} 条；发现问题 {len(fs)} 条（高 {sum(f.level == "高" for f in fs)}、中 {sum(f.level == "中" for f in fs)}、低 {sum(f.level == "低" for f in fs)}、提示 {sum(f.level == "提示" for f in fs)}）')
    cat, q, why = cat_info
    if cat:
        L.append(f'- 管理类别（HJ 1259-2022 4.2）：**{cat}**——{why}。设区的市可以另行确定类别，以系统里核定的为准。')
    L.append('')
    if dls:
        L.append('## 接下来的截止日')
        L.append('')
        for d, what in dls:
            L.append(f'- {_d(d)}：{what}')
        L.append('')
    L.append('## 问题清单')
    L.append('')
    if not fs:
        L.append('没发现问题。')
    else:
        order = {'高': 0, '中': 1, '低': 2, '提示': 3}
        L.append('| 级别 | 行 | 问题 | 怎么改 / 依据 | 对应法典第1175条 |')
        L.append('|---|---|---|---|---|')
        for f in sorted(fs, key=lambda x: (order[x.level], x.line)):
            it = f'第{f.item}项：{fadian_fine(f.item)}' if f.item else '—'
            L.append(f'| {f.level} | {f.line} | {f.what} | {f.fix} | {it} |')
    L.append('')
    items = sorted({f.item for f in fs if f.item})
    if items:
        L.append('## 涉及的罚则（法典 vs 原固废法）')
        L.append('')
        L.append('| 法典第1175条 | 内容 | 法典罚款（2026-08-15 起） | 原固废法第112条 |')
        L.append('|---|---|---|---|')
        for i in items:
            L.append(f'| 第{i}项 | {FADIAN_1175[i]} | {fadian_fine(i)} | {OLD_112[i][0]}：{OLD_112[i][1]} |')
        L.append('')
        L.append('法典第一千一百七十五条是“责令改正，没收违法所得，并处以罚款”——不是先改正后罚；“先改正、拒不改正才罚”的是第一千一百七十一条第二款（一般工业固废台账）。初次违法、危害后果轻微并及时改正的，可按《行政处罚法》第三十三条不予处罚。')
        L.append('')
    L.append('> 本报告由 hw-ledger-check 离线生成，不是法律意见。')
    return '\n'.join(L) + '\n'


def penalty_table():
    L = ['| 法典第1175条 | 内容 | 法典罚款 | 原固废法第112条 |', '|---|---|---|---|']
    for i, t in FADIAN_1175.items():
        L.append(f'| 第{i}项 | {t} | {fadian_fine(i)} | {OLD_112[i][0]}：{OLD_112[i][1]} |')
    return '\n'.join(L) + '\n'


# ---------------------------------------------------------------- 命令行
def main(argv=None):
    ap = argparse.ArgumentParser(prog='hw_ledger_check', description='危险废物产生单位台账离线自检（HJ 1259-2022 + 生态环境法典第1175条）')
    ap.add_argument('--version', action='version', version=__version__)
    sub = ap.add_subparsers(dest='cmd')

    c = sub.add_parser('check', help='检查台账 CSV')
    c.add_argument('csv')
    c.add_argument('--today', help='按哪天算（默认今天），YYYY-MM-DD')
    c.add_argument('--unit-type', choices=['产生', '经营'], default='产生', help='产生单位（默认）或危废经营单位')
    c.add_argument('--province', default='', help='省份简称，如 广东/浙江/安徽，用来套地方贮存期限')
    c.add_argument('--self-dispose', action='store_true', help='有自行利用处置设施（直接重点监管）')
    c.add_argument('--licensed-list', help='有效经营许可证编号清单（每行一个）')
    c.add_argument('-o', '--out', help='报告输出 .md（默认打印）')

    k = sub.add_parser('classify', help='按年产生量判管理类别并列截止日')
    k.add_argument('tons', nargs='+', help='年份=吨，如 2024=6.2 2025=11.5 2026=9')
    k.add_argument('--today')
    k.add_argument('--self-dispose', action='store_true')

    sub.add_parser('penalty', help='打印法典第1175条与原固废法第112条罚款对照表')

    a = ap.parse_args(argv)
    today = dt.date.fromisoformat(a.today) if getattr(a, 'today', None) else dt.date.today()

    if a.cmd == 'penalty':
        sys.stdout.write(penalty_table())
        return 0
    if a.cmd == 'classify':
        yt = {}
        for s in a.tons:
            y, _, t = s.partition('=')
            yt[int(y)] = float(t)
        cat, q, why = classify(yt, a.self_dispose)
        print(f'管理类别：{cat}——{why}')
        for d, what in deadlines(cat, today):
            print(f'  {_d(d)}  {what}')
        return 0
    if a.cmd == 'check':
        hm, rows = read_rows(a.csv)
        lic = None
        if a.licensed_list:
            with open(a.licensed_list, encoding='utf-8-sig') as fh:
                lic = fh.read().split()
        fs = check_rows(rows, today, a.unit_type, a.province, lic, hm)
        yt, skipped = yearly_generation(rows)
        cat_info = classify(yt, a.self_dispose, a.unit_type == '经营')
        if skipped:
            cat_info = (cat_info[0], cat_info[1], cat_info[2] + f'；另有 {skipped} 条产生记录单位不是重量、没算进去，折成吨后再判')
        dls = deadlines(cat_info[0], today) if cat_info[0] else []
        rep = render(a.csv, rows, fs, today, cat_info, dls, a.unit_type, a.province)
        if a.out:
            with open(a.out, 'w', encoding='utf-8') as fh:
                fh.write(rep)
            print(f'已写 {a.out}：{len(fs)} 条问题')
        else:
            sys.stdout.write(rep)
        return 1 if any(f.level == '高' for f in fs) else 0
    ap.print_help()
    return 0


if __name__ == '__main__':
    sys.exit(main())
