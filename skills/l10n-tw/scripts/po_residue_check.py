#!/usr/bin/env python3
"""
po_residue_check.py — 抓出 zh-TW PO 檔中的「翻譯殘留」（看似已翻譯、實則未譯）。

msgfmt / po_verify / msgmerge / Weblate 的「已翻譯」判定只看 msgstr 非空，
因此 msgstr 逐字照抄英文的條目會被算成已翻譯。本工具補上三層殘留稽查：

  [A] msgstr == msgid           逐字照抄（英文殘留）→ 預設僅報告
  [B] msgstr 無任何 CJK 字元    可能合法（技術名／縮寫）→ 預設僅報告
  [C] msgstr 含簡體字殘留       正體中文無合法案例 → FAIL

預設只以 [C] 判定 FAIL；[A]／[B] 逐條列出供人工分診，--strict 時三者皆 FAIL。
（[A] 大量命中屬正常：作者名、識別字、指令範例、正則等本就 msgstr == msgid，
 故不宜預設硬罰，否則逼出逐專案白名單，反而使清單腐化。）

結構性例外（計入 [K]）：msgid 完全由格式規格／數字／標點／單位詞組成
（如 '%s %u'、'%u Mb/s'、'2'、'ms'），本就不含可譯內容。

專案留痕檔（--whitelist FILE）：每行一條已人工判定合法的精確 msgid
（'#' 開頭為註解）；命中條目計入 [K]，不再重複報告。留痕屬專案資產，
建議置於專案目錄並隨專案維護。

用法:
    python3 po_residue_check.py <file.po>
    python3 po_residue_check.py <file.po> --whitelist residue-whitelist.txt
    python3 po_residue_check.py <file.po> --strict      # [A]／[B] 亦計為 FAIL
    python3 po_residue_check.py --self-check

Exit code: 0 = PASS；1 = FAIL（預設見 [C]，--strict 時含 [A]／[B]）；
           2 = 參數錯誤（argparse 用法錯誤）。
"""

import argparse
import re
import sys
from pathlib import Path

import polib

# CJK 字元類別：含漢字、假名、CJK 標點、全形／相容形（全形標點亦是本地化證據）。
CJK = re.compile('[\u2e80-\u2fff\u3000-\u303f\u3041-\u3096\u30a1-\u30ff'
                 '\u3105-\u312d\u3200-\u32ff\u3400-\u4db5\u4e00-\u9fcc'
                 '\uf900-\ufaff\ufe30-\ufe4f\uff00-\uffef]')

# 結構性例外：msgid 中允許出現的「單位」字母 token。
UNITS = {
    'ms', 's', 'Hz', 'MHz', 'GHz', 'Mb', 'Mbit', 'KB', 'MB', 'GB', 'TB',
    'bytes', 'b', 'B',
}

SIMPLIFIED_FILE = Path(__file__).resolve().parent.parent / 'references' / 'simplified-only.txt'


# c-format 規格：%[argnum$][flags][width][.precision][length]conversion，另含 %%。
_FORMAT_SPEC = re.compile(
    r'%(?:\d+\$)?[-+ #0]*(?:\d+|\*)?(?:\.(?:\d+|\*))?'
    r'(?:hh|h|ll|l|L|j|z|t)?[diouxXeEfFgGaAcsp]|%%')


def is_structural(msgid: str) -> bool:
    """msgid 完全由格式／數字／標點／單位組成 → 無可譯內容（觸發率低）。"""
    # 先剝離完整 c-format 規格（%s、%u、%lld、%1$s、%2$zd、%1$-25s、%2$#.4x…），
    # 避免規格內的字母（含旗標／寬度／精度）被誤判為單位。
    stripped = _FORMAT_SPEC.sub('', msgid)
    for tok in re.findall(r'[A-Za-z]+', stripped):
        if tok not in UNITS:
            return False
    return True


def load_simplified_set(path: Path) -> set[str]:
    """載入簡體專用字集：收集所有非註解、非空白字元。"""
    chars: set[str] = set()
    with open(path, encoding='utf-8') as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith('#'):
                continue
            chars.update(line)
    return chars


def load_whitelist(path: str | None) -> set[str]:
    if not path:
        return set()
    out = set()
    with open(path, encoding='utf-8') as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith('#'):
                out.add(line)
    return out


def analyze(entries, whitelist: set[str], simplified: set[str], strict: bool) -> dict:
    """稽核一組條目。

    entries: 可迭代的 (msgid, [msgstr...], occurrences) 三元組。
    回傳 dict：identical／nocjk／simpl 清單，kept_structural／kept_whitelist 計數，
              以及 bad（是否 FAIL）。
    """
    identical, nocjk, simpl = [], [], []
    kept_structural = kept_whitelist = 0

    for msgid, msgs, occ in entries:
        if not msgid:
            continue
        msgs = [m for m in msgs if m and m.strip()]
        if not msgs:
            continue
        if msgid in whitelist:
            kept_whitelist += 1
            continue
        ident = any(m == msgid for m in msgs)
        if ident and is_structural(msgid):
            kept_structural += 1
            continue
        if ident:
            identical.append((msgid, next(m for m in msgs if m == msgid), occ))
            continue
        no_cjk = [m for m in msgs if not CJK.search(m)]
        if no_cjk:
            nocjk.append((msgid, no_cjk[0], occ))
            continue
        hit = sorted({ch for m in msgs for ch in m if ch in simplified})
        if hit:
            simpl.append((msgid, msgs[0], hit))

    bad = bool(simpl) or (strict and (identical or nocjk))
    return {
        'identical': identical,
        'nocjk': nocjk,
        'simpl': simpl,
        'kept_structural': kept_structural,
        'kept_whitelist': kept_whitelist,
        'bad': bad,
    }


def report(path: str, examined: int, res: dict) -> None:
    print(f'PO: {path}')
    print(f'examined: {examined} entries')
    print()
    print(f"[A] msgstr == msgid（逐字照抄）: {len(res['identical'])}")
    for m, s, occ in res['identical']:
        print(f'    {m[:78]!r}')
        if occ:
            print(f'        src={occ}')
    print()
    print(f"[B] msgstr 無 CJK（可能合法，須人工判定）: {len(res['nocjk'])}")
    for m, s, occ in res['nocjk']:
        print(f'    {m[:70]!r}  =>  {s[:45]!r}')
        if occ:
            print(f'        src={occ}')
    print()
    print(f"[C] 簡體字殘留: {len(res['simpl'])}")
    for m, s, hit in res['simpl']:
        print(f'    {m[:70]!r}  ({", ".join(hit)})')
    print()
    print(f"[K] 豁免 — 結構例外: {res['kept_structural']}, 留痕: {res['kept_whitelist']}")
    print()
    print('RESULT:', 'FAIL' if res['bad'] else 'PASS')


def self_check() -> bool:
    """以已知案例驗證 analyze 與字集；不通過則回報 False。"""
    simplified = load_simplified_set(SIMPLIFIED_FILE)

    # 字集層級：常見簡體字須在集內；繁簡同形字（台、游、后…）不得在集內。
    known_simp = '们说认读错块经济计机络档讯户网软发过运这连进远'
    for ch in known_simp:
        if ch not in simplified:
            print(f'  ❌ self-check: 簡體字 {ch!r} 不在字集內')
            return False
    for ch in '台游后里只准占吃群面出表干并术':
        if ch in simplified:
            print(f'  ❌ self-check: 繁簡同形字 {ch!r} 誤入字集')
            return False

    def run(entries, strict=False, whitelist=frozenset()):
        return analyze(entries, set(whitelist), simplified, strict)

    cases = [
        # 照抄：預設 [A] 僅報告、不 FAIL；--strict 才 FAIL
        ('照抄預設', [('Delete all records', ['Delete all records'], [])], False, frozenset(),
         lambda r: len(r['identical']) == 1 and not r['bad']),
        ('照抄 strict', [('Delete all records', ['Delete all records'], [])], True, frozenset(),
         lambda r: len(r['identical']) == 1 and r['bad']),
        # 無 CJK 但譯文不同 → [B] 列出，預設不 FAIL
        ('無 CJK', [('Delete', ['Purge'], [])], False, frozenset(),
         lambda r: len(r['nocjk']) == 1 and not r['bad']),
        # 簡體殘留 → [C] FAIL
        ('簡體殘留', [('Open file', ['开启档案'], [])], False, frozenset(),
         lambda r: len(r['simpl']) == 1 and r['bad']),
        # 結構例外 → [K]，不 FAIL
        ('結構例外', [('%u Mb/s', ['%u Mb/s'], [])], False, frozenset(),
         lambda r: r['kept_structural'] == 1 and not r['bad']),
        # 留痕 → [K]，不 FAIL
        ('留痕', [('fifo', ['fifo'], [])], False, frozenset({'fifo'}),
         lambda r: r['kept_whitelist'] == 1 and not r['bad']),
        # 繁簡同形字（台灣）不得誤判 [C]
        ('同形字不誤判', [('Taiwan', ['台灣'], [])], False, frozenset(),
         lambda r: not r['simpl'] and not r['nocjk'] and not r['bad']),
        # 全形標點屬本地化證據，不得誤判 [B]
        ('全形標點', [('x: y', ['x：y'], [])], False, frozenset(),
         lambda r: not r['nocjk'] and not r['bad']),
    ]
    ok = True
    for name, entries, strict, wl, pred in cases:
        res = run(entries, strict, wl)
        if not pred(res):
            ok = False
            print(f'  ❌ self-check failed: {name}')
    if ok:
        print(f'  ✅ po_residue_check self-check passed（字集 {len(simplified)} 字）')
    return ok


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('po', nargs='?', help='PO 檔路徑')
    ap.add_argument('--whitelist', metavar='FILE',
                    help='專案留痕檔：每行一條已判定合法的精確 msgid')
    ap.add_argument('--strict', action='store_true',
                    help='[A]（照抄）與 [B]（無 CJK）亦計為 FAIL；預設僅 [C] FAIL')
    ap.add_argument('--self-check', action='store_true',
                    help='執行內建自我檢查並退出')
    args = ap.parse_args()

    if args.self_check:
        return 0 if self_check() else 1

    if not args.po:
        ap.error('po 是必填參數（或使用 --self-check）')

    if not SIMPLIFIED_FILE.exists():
        print(f'❌ 找不到簡體字集: {SIMPLIFIED_FILE}', file=sys.stderr)
        return 1
    if not Path(args.po).exists():
        print(f'❌ 找不到 PO 檔: {args.po}', file=sys.stderr)
        return 1
    if args.whitelist and not Path(args.whitelist).exists():
        print(f'❌ 找不到留痕檔: {args.whitelist}', file=sys.stderr)
        return 1

    simplified = load_simplified_set(SIMPLIFIED_FILE)
    whitelist = load_whitelist(args.whitelist)
    try:
        po = polib.pofile(args.po)
    except Exception as ex:
        print(f'❌ 無法解析 PO 檔 {args.po}: {ex}', file=sys.stderr)
        return 1

    entries = [
        (e.msgid,
         ([e.msgstr] if isinstance(e.msgstr, str) else []) + list(e.msgstr_plural.values()),
         e.occurrences[:2])
        for e in po if e.msgid
    ]
    res = analyze(entries, whitelist, simplified, args.strict)
    report(args.po, len(entries), res)
    return 1 if res['bad'] else 0


if __name__ == '__main__':
    sys.exit(main())
