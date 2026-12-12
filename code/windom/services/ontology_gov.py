'''本体对齐、血缘与版本治理（docs/本体应用.md 6.6）。

- 对齐：外部点位名/设备编码 -> 本体概念，用 SKOS 匹配类型表达；不真正等价的只记 closeMatch 等，不强行等同。
- 血缘：把关系上的来源/抽取模型/审核人字段映射为 PROV-O 词汇导出。
- 版本：ontology.py 变更走 草稿->评审->生效->废弃，评审人不能是提案人。
'''
from __future__ import annotations

import datetime as dt
import hashlib
import json
from pathlib import Path
from typing import Optional

from .. import db, ontology as ont
from ..db import J
from . import kg

MATCH_KINDS = ('exactMatch', 'closeMatch', 'broadMatch', 'narrowMatch')
# 只有 exactMatch 可以做等值替换（可以拿它替代本体概念参与查询/推理）。
# 其余三种是"有关系但不相等"，教材第 9 章 9.2.2 把等价(≡)与包含(⊑)、关联(↔)分开讲：
# 把 closeMatch 当 exactMatch 用，等于把「齿轮箱轴承温度」当成「齿轮箱油温」，
# 在排序与告警归并上会得到错误结论。
STRICT_KINDS = ('exactMatch',)
UTC = dt.timezone.utc

# 本体真相源：三份文件共同构成结构指纹。只改 TTL 不改 Python 时，指纹也必须变，
# 否则「绕过评审改本体」会漏检（D05-D10 文档 D08 节）。
ONTOLOGY_DIR = Path(__file__).resolve().parents[2] / 'ontology'
TRUTH_FILES = ('ontology.ttl', 'shapes.ttl')


# ------------------------------------------------------------------ 对齐
def _target_exists(onto_type: str, onto_key: str) -> bool:
    if onto_type == 'SensorType':
        return onto_key in ont.SENSOR_NAME
    if onto_type not in ont.ENTITY_TYPES:
        return False
    return kg.get_entity(onto_type, onto_key) is not None


def add_mapping(ext_system: str, ext_code: str, onto_type: str, onto_key: str, match_kind: str = 'exactMatch',
                note: Optional[str] = None) -> int:
    if match_kind not in MATCH_KINDS:
        raise ValueError(f'匹配类型须为 {MATCH_KINDS}')
    if not _target_exists(onto_type, onto_key):
        raise ValueError(f'本体中不存在 {onto_type}:{onto_key}')
    ex = db.q1('SELECT id FROM ontology_mappings WHERE ext_system=%s AND ext_code=%s AND onto_key=%s', (ext_system, ext_code, onto_key))
    if ex:
        db.x('UPDATE ontology_mappings SET match_kind=%s, note=%s, onto_type=%s WHERE id=%s', (match_kind, note, onto_type, ex['id']))
        return ex['id']
    return db.insert('ontology_mappings', {'ext_system': ext_system, 'ext_code': ext_code, 'onto_type': onto_type,
                                           'onto_key': onto_key, 'match_kind': match_kind, 'note': note}, returning='id')['id']


def resolve(ext_system: str, ext_code: str, exact_only: bool = True,
            allow_close: bool = False) -> list[dict]:
    '''外部编码 → 本体概念。

    默认只返回 `exactMatch`：可以拿它替代本体概念用。这是唯一"可以直接等同"的强度。

    默认丢弃 `closeMatch` 的后果是调用方无法区分「没有映射」和「有映射但不精确」——
    `SCADA.GB_BEARING_TEMP` 明明有一条记录，`resolve()` 却返回空列表，看起来像点位没接。
    所以给一条降级通道：`allow_close=True` 时把 `closeMatch` 一并返回，并在每条记录上
    标注 `is_exact`，由调用方自己决定"近似能不能用"（例如只用于提示，不用于推理）。

    `exact_only=False` 是更粗的开关，返回全部四种强度（含 broad/narrow），不标注语义。
    '''
    rows = db.q('SELECT * FROM ontology_mappings WHERE ext_system=%s AND ext_code=%s ORDER BY id', (ext_system, ext_code))
    if allow_close:
        out = []
        for r in rows:
            if r['match_kind'] not in ('exactMatch', 'closeMatch'):
                continue
            out.append({**r, 'is_exact': r['match_kind'] in STRICT_KINDS})
        return out
    return [r for r in rows if r['match_kind'] == 'exactMatch'] if exact_only else rows


def resolve_one(ext_system: str, ext_code: str) -> dict:
    '''解析单个点位，返回「用了哪条映射、可不可信」的显式结论。

    `status` 三态，比空列表更能说明问题：
      exact    有精确映射，可以等同替换
      close    只有近似映射，**不能等同**（可用于提示，不可用于推理与告警归并）
      unmapped 完全没有映射，需要登记

    这里始终把 closeMatch 一并取出，否则 `unmapped` 会把"有但不精确"和"根本没有"
    混成一件事——而区分这两件事正是这个接口存在的理由。
    '''
    rows = resolve(ext_system, ext_code, allow_close=True)
    if not rows:
        return {'system': ext_system, 'code': ext_code, 'status': 'unmapped', 'mapping': None,
                'is_exact': False, 'usable': False}
    rec = rows[0]
    return {'system': ext_system, 'code': ext_code,
            'status': 'exact' if rec['is_exact'] else 'close',
            'mapping': rec, 'is_exact': rec['is_exact'], 'usable': rec['is_exact'],
            'other_matches': rows[1:]}


def unmapped(ext_system: str, codes: list[str], include_close: bool = False) -> list[str]:
    '''没有精确映射的外部编码（接入 SCADA/EAM 前的缺口清单）。

    `include_close=True` 时把只有近似映射的点位也视为"已登记"，用于区分
    「完全没见过这个点位」和「见过但只敢记近似」。
    '''
    return [c for c in codes if not resolve(ext_system, c, allow_close=include_close)]


def seed_default_mappings() -> dict:
    n = 0
    for s in ont.SENSORS:
        add_mapping('SCADA', 'SCADA.' + s[0].upper(), 'SensorType', s[0])
        n += 1
    add_mapping('SCADA', 'SCADA.GB_BEARING_TEMP', 'SensorType', 'gearbox_oil_temp', 'closeMatch', '测点为齿轮箱轴承温度，与油温相关但不等价')
    for t in db.q("SELECT key FROM kg_entities WHERE type='Turbine' AND status<>'deprecated' ORDER BY key"):
        add_mapping('EAM', 'EAM-' + t['key'].replace('-', ''), 'Turbine', t['key'])
        n += 1
    return {'mappings': n + 1}


# ------------------------------------------------------------------ 血缘 (PROV-O)
PROV_CONTEXT = {'prov': 'http://www.w3.org/ns/prov#', 'wind': 'urn:windom:ontology#'}


def prov_of_relation(rel_id: int) -> Optional[dict]:
    r = db.q1('''SELECT r.*, s.type st, s.key sk, d.type dtp, d.key dk FROM kg_relations r
                 JOIN kg_entities s ON s.id=r.src JOIN kg_entities d ON d.id=r.dst WHERE r.id=%s''', (rel_id,))
    if not r:
        return None
    node = {'@id': f'wind:rel/{r["id"]}', '@type': 'prov:Entity', 'wind:statement': f'{r["st"]}:{r["sk"]} -{r["rel"]}-> {r["dtp"]}:{r["dk"]}',
            'prov:generatedAtTime': r['valid_from'].isoformat() if r['valid_from'] else None,
            'prov:invalidatedAtTime': r['valid_to'].isoformat() if r['valid_to'] else None,
            'wind:confidence': r['confidence'], 'wind:version': r['version']}
    if r['source_id']:
        node['prov:wasDerivedFrom'] = {'@id': f'wind:source/{r["source_type"]}/{r["source_id"]}', 'wind:locator': r['source_locator']}
    if r['extract_model']:
        node['prov:wasGeneratedBy'] = {'@type': 'prov:Activity', 'prov:wasAssociatedWith': {'@id': f'wind:agent/{r["extract_model"]}', '@type': 'prov:SoftwareAgent'}}
    if r['reviewer']:
        node['prov:wasAttributedTo'] = {'@id': f'wind:agent/{r["reviewer"]}', '@type': 'prov:Agent'}
    return node


def export_prov(limit: int = 200, source_type: Optional[str] = None) -> dict:
    rows = db.q('SELECT id FROM kg_relations WHERE (%s::text IS NULL OR source_type=%s) ORDER BY id DESC LIMIT %s', (source_type, source_type, limit))
    return {'@context': PROV_CONTEXT, '@graph': [prov_of_relation(r['id']) for r in rows]}


# ------------------------------------------------------------------ 版本生命周期
_ALLOWED = {'draft': {'in_review'}, 'in_review': {'effective', 'draft'}, 'effective': {'deprecated'}}


def _file_digests() -> dict[str, str]:
    """TTL 真相源的内容摘要。文件缺失时记 'missing'，这样「删掉文件」也算一次变更。"""
    out: dict[str, str] = {}
    for name in TRUTH_FILES:
        p = ONTOLOGY_DIR / name
        out[name] = hashlib.sha256(p.read_bytes()).hexdigest()[:16] if p.exists() else 'missing'
    return out


def content_hash() -> str:
    """结构指纹：Python 侧的类型/关系声明 + 两个 TTL 真相源的并集。

    三者任一处变化，指纹都会变。这样 `drift()` 才能覆盖「只改 TTL 绕过评审」这一类。
    注意：TTL 按内容做摘要（而非解析后比对），注释变动也会计入——这是有意的，
    注释里的口径说明同样属于需要评审的本体内容。
    """
    payload = {'entities': sorted(ont.ENTITY_TYPES),
               'relations': {k: [v[0], sorted(v[1]), sorted(v[2])] for k, v in sorted(ont.RELATION_SPEC.items())},
               'files': _file_digests()}
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:16]


def _get(version: str) -> dict:
    r = db.q1('SELECT * FROM ontology_versions WHERE version=%s', (version,))
    if not r:
        raise ValueError(f'本体版本不存在: {version}')
    return r


def _check(row: dict, to: str) -> None:
    if to not in _ALLOWED.get(row['status'], set()):
        raise ValueError(f'本体版本 {row["version"]} 不能从 {row["status"]} 转为 {to}')


def propose(version: str, author: str, changes: list[str]) -> dict:
    return db.insert('ontology_versions', {'version': version, 'author': author, 'changes': J(changes),
                                          'snapshot_hash': content_hash(), 'snapshot_files': J(_file_digests())})


def submit_review(version: str) -> dict:
    r = _get(version)
    _check(r, 'in_review')
    db.x("UPDATE ontology_versions SET status='in_review', snapshot_hash=%s, snapshot_files=%s WHERE id=%s",
         (content_hash(), J(_file_digests()), r['id']))
    return _get(version)


def approve(version: str, reviewer: str) -> dict:
    r = _get(version)
    _check(r, 'effective')
    if reviewer == r['author']:
        raise PermissionError('评审人不能是提案人')
    with db.tx():
        db.x("UPDATE ontology_versions SET status='deprecated', deprecated_at=now() WHERE status='effective'")
        db.x("UPDATE ontology_versions SET status='effective', reviewer=%s, effective_at=now() WHERE id=%s", (reviewer, r['id']))
    return _get(version)


def reject(version: str, reviewer: str, reason: str) -> dict:
    r = _get(version)
    _check(r, 'draft')
    db.x("UPDATE ontology_versions SET status='draft', reviewer=%s, note=%s WHERE id=%s", (reviewer, reason, r['id']))
    return _get(version)


def deprecate(version: str) -> dict:
    r = _get(version)
    _check(r, 'deprecated')
    db.x("UPDATE ontology_versions SET status='deprecated', deprecated_at=now() WHERE id=%s", (r['id'],))
    return _get(version)


def current() -> Optional[dict]:
    return db.q1("SELECT * FROM ontology_versions WHERE status='effective' ORDER BY effective_at DESC LIMIT 1")


def drift() -> dict:
    '''ontology.py 与 TTL 真相源的整体内容，同生效版本快照比对：不一致说明有未经评审的本体变更。'''
    cur = current()
    now_hash = content_hash()
    out = {'current': cur['version'] if cur else None, 'snapshot_hash': cur['snapshot_hash'] if cur else None,
           'content_hash': now_hash, 'drift': bool(cur) and cur['snapshot_hash'] != now_hash,
           'files': _file_digests()}
    # 快照里存了当时的文件摘要时，指出具体是哪份变了（老快照该字段为空，跳过）
    snap_files = (cur or {}).get('snapshot_files') or None
    if snap_files:
        out['changed_files'] = sorted(k for k, v in out['files'].items() if snap_files.get(k) != v)
    return out
