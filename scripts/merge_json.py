import os
import re
import json
import glob
import shutil
import uuid
import copy
import sys
import hashlib
from datetime import datetime, timedelta, timezone

from common import is_blank, album_type_ok, SCHEMA

MAX_PROCESSED_FILES = 30
CLEAR = "!clear"  # 既存値を消したいときにIssueへ入力する特別な値
ARTIST_JOIN = ", "  # 複数アーティストの連結文字（issue_to_json.py と揃える）。分割は「, 」「、」「×」のどれでも読む
LOGID_LENGTH = 12  # logid の桁数（UUIDの先頭から取る16進数）
NOTICE_FILE = "merge_notice.md"  # 削除対象が見つからなかった等をIssueにコメントするための一時ファイル（コミットされない）
NOTICES = []
REPORT_JSON = "queue_report.json"  # 同じ内容の機械可読版（inbox_to_json.py --finish が使う。コミットされない）
REPORT_FILE = "queue_report.md"  # 詳細なエラー原因の一覧（コミットされない。Actionsの実行結果画面にも出す）
REPORT = []  # {"target","file","index","level","reason"}
CTX = {"target": "", "file": "", "index": None}


class _Tee:
    """標準出力をそのまま流しつつ、【スキップ】【警告】【エラー】の行を、どのファイル何件目かと一緒に記録する"""

    def __init__(self, base):
        self.base = base
        self.buf = ""

    def write(self, text):
        self.base.write(text)
        self.buf += text
        while "\n" in self.buf:
            line, self.buf = self.buf.split("\n", 1)
            for mark, level in (("【スキップ】", "skip"), ("【警告】", "warn"), ("【エラー】", "error")):
                if line.startswith(mark):
                    report_add(level, line[len(mark):].strip())
                    break
        return len(text)

    def flush(self):
        self.base.flush()

    def __getattr__(self, name):
        return getattr(self.base, name)


def report_add(level, reason, **over):
    row = {"target": CTX["target"], "file": CTX["file"], "index": CTX["index"], "level": level, "reason": reason}
    row.update(over)
    REPORT.append(row)


def explain_json_error(file_path, e):
    """JSONの構文エラーを、行・桁・該当箇所つきで分かりやすい文にする"""
    msg = f"JSONの形式が不正です（{e.lineno}行目 {e.colno}桁目付近: {e.msg}）"
    try:
        with open(file_path, "r", encoding="utf-8") as f:
            lines = f.read().split("\n")
        if 0 < e.lineno <= len(lines):
            msg += f" / 該当行: `{lines[e.lineno - 1].strip()[:80]}`"
    except Exception:
        pass
    hints = {
        "Expecting ',' delimiter": "（カンマ , の付け忘れ、または括弧・引用符の閉じ忘れの可能性）",
        "Expecting property name": "（最後の項目の後ろに余計なカンマ , がある可能性）",
        "Expecting value": "（値が空、または余計なカンマの可能性）",
        "Unterminated string": "（文字列の \" が閉じられていません）",
        "Extra data": "（JSONの後ろに余計な文字があります。複数のオブジェクトは [ ] で囲んでください）",
    }
    for k, v in hints.items():
        if e.msg.startswith(k):
            msg += v
            break
    return msg


def write_report():
    """REPORT を queue_report.md と GITHUB_STEP_SUMMARY に書く。問題がなければ何も出さない"""
    for fp in (REPORT_FILE, REPORT_JSON):
        if os.path.exists(fp):
            os.remove(fp)
    if not REPORT:
        return
    with open(REPORT_JSON, "w", encoding="utf-8") as f:
        json.dump(REPORT, f, ensure_ascii=False)
    names = {"skip": "スキップ", "warn": "警告", "error": "エラー"}
    lines = ["### キュー処理の詳細（エラー・スキップの原因）", "",
             "| 種別 | 対象 | ファイル | 件目 | 原因 |", "|---|---|---|---|---|"]
    for r in REPORT:
        reason = str(r["reason"]).replace("|", "\\|").replace("\n", " ")
        if len(reason) > 300:
            reason = reason[:300] + "…"
        idx = "" if r["index"] is None else str(r["index"] + 1)
        lines.append(f"| {names.get(r['level'], r['level'])} | {r['target']} | {os.path.basename(r['file'])} | {idx} | {reason} |")
    lines += ["", "エラーのファイルはキューに残り、次回の実行で再試行されます（JSONを直して同じ場所に置き直すか、Actionsの Run workflow で再実行）。"]
    text = "\n".join(lines) + "\n"
    with open(REPORT_FILE, "w", encoding="utf-8") as f:
        f.write(text)
    summ = os.environ.get("GITHUB_STEP_SUMMARY")
    if summ:
        with open(summ, "a", encoding="utf-8") as f:
            f.write(text)
REPEAT_LIMIT = 60  # 繰り返し登録の最大件数
ISSUE_MAP_FILE = "data/issue_map.json"  # {Issue番号: logid}  Issue再編集時に同じログを更新するための対応表

# 新規追加で groups / member が何も入力されなかったときの既定値
DEFAULT_GROUPS = ["G2", "L2"]
DEFAULT_MEMBERS = {  # setlist: artist ごとの既定値
    "Girls²": ["G2"],
    "Laki": ["L2"],
}

# フォームのグループ選択肢（issue_to_json.py と揃える。groups の並び順にも使う）
G2_OPTIONS = ["G2", "YZH", "MMK", "MSK", "YOK", "KUR", "MNM", "KIR", "TOA", "RAN"]
L2_OPTIONS = ["L2", "RIN", "TBK", "HIR", "YUW", "KAN", "RRK", "AKR", "KIK", "YUR"]

TARGETS = [
    {
        "name": "logs",
        "queue_dir": "data/logs/queue/",
        "processed_dir": "data/logs/processed/",
        "main_file": "data/logs/logs.json",
        "key_fields": SCHEMA["logs"]["key_fields"],
        "order": SCHEMA["logs"]["order"],
        "clear_to_empty_list": [],
        "append_lists": ["tags", "sns"],  # 更新時は上書きせず、既存の値に新しいものだけ追記する
        "sort_key": lambda x: (x.get("date") or "", x.get("time") or ""),
        "sort_reverse": True,
        "index_file": "data/logs/logs_index.json",  # 検索・候補用の軽量版（helperが先に読む）
        "index_fields": SCHEMA["logs"]["index_fields"],
    },
    {
        "name": "setlist",
        "queue_dir": "data/setlist/queue/",
        "processed_dir": "data/setlist/processed/",
        "main_file": "data/setlist/setlist.json",
        "key_fields": SCHEMA["setlist"]["key_fields"],
        "order": SCHEMA["setlist"]["order"],
        "clear_to_empty_list": [],
        "sort_key": lambda x: x.get("setlistid") or "",
        "sort_reverse": True,
        "index_file": "data/setlist/setlist_index.json",
        "index_fields": SCHEMA["setlist"]["index_fields"],
        "index_song_titles": True,  # songs は曲名の配列だけを入れる
    },
    {
        "name": "songs",
        "queue_dir": "data/songs/queue/",
        "processed_dir": "data/songs/processed/",
        "main_file": "data/songs/songs.json",
        "key_fields": SCHEMA["songs"]["key_fields"],
        "order": SCHEMA["songs"]["order"],
        "clear_to_empty_list": [],
        "sort_key": None,  # 追加順のまま
        "sort_reverse": False,
    },
    {
        "name": "albums",
        "queue_dir": "data/albums/queue/",
        "processed_dir": "data/albums/processed/",
        "main_file": "data/albums/albums.json",
        "key_fields": SCHEMA["albums"]["key_fields"],
        "order": SCHEMA["albums"]["order"],
        "clear_to_empty_list": [],
        "sort_key": lambda x: (x.get("date") or "", x.get("title") or ""),
        "sort_reverse": True,
    },
]


# ---------- 共通ヘルパー ----------

def is_clear(v):
    return v == CLEAR or v == [CLEAR]


def key_of(target, item):
    """識別キー。必要な項目が欠けていれば None"""
    vals = tuple(item.get(f) for f in target["key_fields"])
    if any(is_blank(v) for v in vals):
        return None
    return vals


SHORTS_RE = re.compile(r"^https?://(?:www\.|m\.)?youtube\.com/shorts/", re.I)


def sort_sns_shorts(sns):
    """snsの各typeの urls を、YouTube Shorts(URLが /shorts/)を後ろにして並べ直す(同じ種類の中の順番は変えない)。
    viewer は番号を並び順で振るので、通常の動画が先・Shortsが後になる。変わらなければ同じ値をそのまま返す"""
    if not isinstance(sns, list):
        return sns
    out, changed = [], False
    for e in sns:
        if isinstance(e, dict) and isinstance(e.get("urls"), list):
            url_of = lambda u: u if isinstance(u, str) else (u.get("url") if isinstance(u, dict) else "")
            urls = e["urls"]
            srt = [u for u in urls if not SHORTS_RE.match(str(url_of(u) or ""))] + [u for u in urls if SHORTS_RE.match(str(url_of(u) or ""))]
            if srt != urls:
                e, changed = dict(e, urls=srt), True
        out.append(e)
    return out if changed else sns


VIDEO_ICON_CONTENTS = ("GARUGARUCH", "YOUTUBE")  # index.html の VIDEO_ICON_CONTENTS と同じ
YT_VIDEO_RE = re.compile(r"^https?://(?:www\.|m\.|music\.)?(?:youtu\.be/|youtube\.com/(?:watch\?(?:[^#]*&)?v=|shorts/|live/|embed/))[\w-]{11}(?![\w-])")  # index.html の ytOfUrl と同じ
SNS_HOST_TYPES = (("x.com", "x"), ("twitter.com", "x"), ("instagram.com", "instagram"), ("tiktok.com", "tiktok"),
                  ("youtube.com", "youtube"), ("youtu.be", "youtube"), ("cl-live.com", "cl"), ("radiko.jp", "radiko"),
                  ("girls2-fc.jp", "gl2family"))


def sns_type_of_url(url):
    """urlのホストから sns の type を決める(どれにも当たらなければ etc)"""
    m = re.match(r"^https?://([^/:?#]+)", str(url).strip(), re.I)
    host = (m.group(1).lower() if m else "")
    for h, t in SNS_HOST_TYPES:
        if host == h or host.endswith("." + h):
            return t
    return "etc"


def sync_url_to_sns(item):
    """行の url を sns にも入れる(2026-12-23〜)。すでに sns のどこかに同じURLがあれば入れない。
    contents が GARUGARUCH / YOUTUBE の行(映像アイコンが出る行)は、url の形に関係なく入れない(2026-12-24〜。以前は動画1本の url だけ除外)。
    member は行の groups から G2/L2 を除いた個人コード(個人が無ければ空)。変わらなければ同じ item を返す"""
    url = str(item.get("url") or "").strip()
    if not url:
        return item
    if str(item.get("contents") or "").strip().upper() in VIDEO_ICON_CONTENTS:
        return item  # GARUGARUCH / YOUTUBE の行は、url の形に関係なく入れない
    sns = item.get("sns") if isinstance(item.get("sns"), list) else []
    for e in sns:
        for u in (e.get("urls") or []) if isinstance(e, dict) else []:
            if (u.get("url") if isinstance(u, dict) else u) == url:
                return item
    t = sns_type_of_url(url)
    rec = {"url": url, "member": [c for c in (item.get("groups") or []) if c not in ("G2", "L2")]}
    sns = [dict(e) if isinstance(e, dict) else e for e in sns]
    tgt = next((e for e in sns if isinstance(e, dict) and e.get("type") == t), None)
    if tgt is None:
        sns.append({"type": t, "urls": [rec]})
    else:
        tgt["urls"] = list(tgt.get("urls") or []) + [rec]
    return dict(item, sns=sns)


SNS_ROW_TYPES = ("x", "instagram", "tiktok", "youtube", "cl")  # グループ別のSNS行にも入れるリンクの種類
SNS_ROW_TITLES = {("G2",): "SNS\u3000Girls²", ("L2",): "SNS\u3000Laki", ("G2", "L2"): "SNS\u3000Girls² / Laki"}
SNS_TOUCHED = set()  # 今回の登録・更新で触れた行の logid(あとで SNS 行に反映する)


SNS_ACCOUNTS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data", "sns_accounts.json")
SNS_FORCE = set()  # 「SNS行に含める」をONにした登録の logid(公式アカウント以外のリンクも SNS行に入れる)
_FORCE_CUR = [False]  # いま処理している項目が ON か


def load_sns_accounts():
    try:
        with open(SNS_ACCOUNTS_FILE, encoding="utf-8") as fh:
            d = json.load(fh)
    except (OSError, ValueError):
        return None  # ファイルが無い・読めないときは、判定しない(すべて入れる)
    return {k: {str(x).lower() for x in v} for k, v in d.items() if isinstance(v, list)}


def sns_handle(sns_type, url):
    """URL に含まれるアカウント名(小文字)。URL から分からなければ None"""
    m = re.match(r"https?://(?:www\.|m\.)?([^/?#]+)/([^?#]*)", str(url).strip(), re.I)
    if not m:
        return None
    parts = [x for x in m.group(2).split("/") if x]
    if not parts:
        return None
    if sns_type == "x":
        return None if parts[0].lower() in ("i", "intent", "share", "home") else parts[0].lower()
    if sns_type == "instagram":
        if parts[0].lower() == "stories" and len(parts) > 1:
            return parts[1].lower()
        return None if parts[0].lower() in ("p", "reel", "reels", "tv", "stories", "explore", "s") else parts[0].lower()
    if sns_type == "tiktok":
        return parts[0][1:].lower() if parts[0].startswith("@") else None
    if sns_type == "youtube":
        return parts[0][1:].lower() if parts[0].startswith("@") else None
    return None


def sns_is_official(sns_type, url, accounts):
    """アカウント名が URL から分かるときだけ、sns_accounts.json にあるかで判定する(分からないものは True)"""
    if accounts is None:
        return True
    h = sns_handle(sns_type, url)
    return h is None or h in accounts.get(sns_type, set())


def propagate_sns_rows(main_data, logids=None, force=()):
    """行の sns のリンク(x / instagram / tiktok / youtube / cl)を、同じ日のグループ別のSNS行
    (title: SNS　Girls² / SNS　Laki / 両方なら SNS　Girls² / Laki)にも入れる(2026-12-24〜)。
    - 元の行の groups に G2 / L2 があるものだけ。SNS行(contents=SNS)自身・DIARY の行(日記の更新通知)と、映像アイコンが出るurl(ほかの行のリンクにあるものも含む)は除く
    - アカウント名がURLから分かるリンクは、data/sns_accounts.json にあるアカウントだけ。force(「SNS行に含める」をONにした登録の logid)の行は、どのアカウントでも入れる
    - どれかのSNS行にすでに同じURLがあれば入れない(重複しない)。その日のSNS行が無ければ新しく作る
    - リンクの member / with / tags は元のまま。SNS行の groups には、個人がすでに並んでいる行だけ、新しい member を足す
    - 元の行から後でリンクを消しても、SNS行のリンクは消さない。logids が None なら全行が対象。入れたリンクの数と新しく作った行の数を返す"""
    accounts = load_sns_accounts()
    icon_urls = {str(r.get("url") or "").strip() for r in main_data  # 映像アイコンが出る行のurl(ほかの行のリンクにあっても、SNS行には入れない)
                 if str(r.get("contents") or "").strip().upper() in VIDEO_ICON_CONTENTS and YT_VIDEO_RE.match(str(r.get("url") or "").strip())}
    sns_rows = [r for r in main_data if r.get("contents") == "SNS"]
    seen = set()
    for r in sns_rows:
        for e in r.get("sns") or []:
            for u in (e.get("urls") or []) if isinstance(e, dict) else []:
                seen.add(u.get("url") if isinstance(u, dict) else u)
    by_key = {(r.get("date"), r.get("title")): r for r in sns_rows}
    added = created = 0
    fresh = set()  # この呼び出しで新しく作ったSNS行(groupsは、グループのコード+リンクのmemberの合計にする)
    src_rows = [r for r in main_data if r.get("contents") not in ("SNS", "DIARY") and (logids is None or r.get("logid") in logids)]
    for r in src_rows:
        key = tuple(c for c in ("G2", "L2") if c in (r.get("groups") or []))
        if not key or not isinstance(r.get("sns"), list):
            continue
        title = SNS_ROW_TITLES[key]
        for e in r["sns"]:
            if not isinstance(e, dict) or e.get("type") not in SNS_ROW_TYPES:
                continue
            for u in e.get("urls") or []:
                rec = dict(u) if isinstance(u, dict) else {"url": u}
                url = str(rec.get("url") or "").strip()
                if not url or url in seen:
                    continue
                if r.get("logid") not in force and not sns_is_official(e["type"], url, accounts):
                    continue
                if url in icon_urls or (str(r.get("contents") or "").strip().upper() in VIDEO_ICON_CONTENTS and YT_VIDEO_RE.match(url)):
                    continue
                tgt = by_key.get((r.get("date"), title))
                if tgt is None:
                    tgt = {"logid": generate_logid({}, main_data), "date": r.get("date"), "time": "", "contents": "SNS", "title": title,
                           "groups": list(key), "sns": []}
                    main_data.append(tgt)
                    by_key[(r.get("date"), title)] = tgt
                    created += 1
                    fresh.add(id(tgt))
                snsl = tgt.setdefault("sns", [])
                ent = next((x for x in snsl if isinstance(x, dict) and x.get("type") == e["type"]), None)
                if ent is None:
                    ent = {"type": e["type"], "urls": []}
                    snsl.append(ent)
                ent["urls"] = list(ent.get("urls") or []) + [{k: rec[k] for k in ("url", "member", "with", "tags") if k in rec} | {"url": url}]
                seen.add(url)
                added += 1
                mem = [c for c in (rec.get("member") or []) if c not in ("G2", "L2")]
                g = tgt.get("groups") or []
                if mem and (id(tgt) in fresh or any(c not in ("G2", "L2") for c in g)):  # 既存行は、個人がすでに並んでいる行だけ(「G2だけ」は全員の意味なので変えない)
                    tgt["groups"] = add_member_groups(g, mem)
                tgt["sns"] = sort_sns_shorts(tgt["sns"])
    return added, created


def reorder(target, item):
    if target.get("name") == "logs":
        item = sync_url_to_sns(item)
        if item.get("logid") and item.get("contents") not in ("SNS", "DIARY"):
            SNS_TOUCHED.add(item["logid"])
            if _FORCE_CUR[0]:
                SNS_FORCE.add(item["logid"])
    if isinstance(item.get("sns"), list):
        item = dict(item, sns=sort_sns_shorts(item["sns"]))  # 登録のたびに、通常の動画を先・Shortsを後にそろえる
    ordered = {k: item[k] for k in target["order"] if k in item}
    for k, v in item.items():
        if k not in ordered:
            ordered[k] = v
    return ordered


def generate_logid(item, main_data):
    """12桁の短いUUID(16進数)を発行。既存のlogidと重複したら振り直す"""
    existing = {e.get("logid") for e in main_data}
    while True:
        new_id = uuid.uuid4().hex[:LOGID_LENGTH]
        if new_id not in existing:
            return new_id


# ---------- ANNIVERSARY（参照型）----------

ANNIV_BLOCKED = ("ANNIVERSARY", "BIRTHDAY")


def linked_annivs(main_data, logid):
    """logid を ref で参照している ANNIVERSARY レコード"""
    return [e for e in main_data if e.get("ref") == logid]


def ensure_anniversary(main_data, logid, suffix=""):
    """参照型の ANNIVERSARY（logid, date, contents, ref だけ）を作る。既にあれば何もしない"""
    src = next((e for e in main_data if e.get("logid") == logid), None)
    if src is None:
        return
    if src.get("ref") or src.get("contents") in ANNIV_BLOCKED:
        NOTICES.append(f"- **ANNIVERSARY**: `{logid}` は contents が ANNIVERSARY / BIRTHDAY（または参照型）のため、記念日は作りませんでした")
        return
    suffix = (suffix or "").strip()
    old = linked_annivs(main_data, logid)
    if old:
        if suffix:  # 重複しては作らない。付与文言が指定されていれば、参照している記念日の文言だけ更新する
            for e in old:
                e["suffix"] = suffix
        return
    rec = {"logid": generate_logid({}, main_data), "date": src.get("date", ""), "contents": "ANNIVERSARY", "ref": logid}
    if suffix:
        rec["suffix"] = suffix
    main_data.append(reorder(TARGETS[0], rec))
    print(f"【追加】ANNIVERSARY（参照）: {rec['logid']} -> {logid}")


def sync_anniv_dates(main_data, logid):
    """元データの date が変わったら、参照している ANNIVERSARY の date も合わせる"""
    src = next((e for e in main_data if e.get("logid") == logid), None)
    if src is None:
        return
    for e in linked_annivs(main_data, logid):
        e["date"] = src.get("date", e.get("date", ""))


def ref_title(main_data):
    """index 用: 参照元の title を使って「 記念日」を付けた title を返す関数を作る"""
    by_id = {e.get("logid"): e for e in main_data}
    def f(e):
        src = by_id.get(e.get("ref"))
        if src and src.get("title"):
            return src["title"] + " " + (e.get("suffix") or "記念日")
        return ""
    return f


# ---------- 更新・新規追加 ----------

# setlistid を date+time で自動付与する contents
SETLISTID_CONTENTS = ("LIVE", "TOUR", "ANNIVERSARYLIVE", "RELEASEEVENT", "FANMEETING")


def autofill_setlistid(record, explicit_clear=False):
    """contents が LIVE / TOUR / RELEASEEVENT で setlistid が未設定なら、date + time(12桁)を setlistid にする。
    time が空・桁数不正のときは何もしない。setlistid を明示的に消す指定(!clear)のときも補完しない"""
    if explicit_clear or record.get("contents") not in SETLISTID_CONTENTS or record.get("setlistid"):
        return
    date, time = record.get("date") or "", record.get("time") or ""
    if re.fullmatch(r"\d{8}", date) and re.fullmatch(r"\d{4}", time):
        record["setlistid"] = date + time


def _sns_urls(e):
    """snsの1要素から urls を [{"url","member"}] にそろえて返す（旧形式の文字列urlや {"type","url"} も読める）"""
    raw = e.get("urls") or ([e["url"]] if e.get("url") else [])
    out = []
    for u in raw:
        if isinstance(u, str):
            out.append({"url": u, "member": []})
        elif isinstance(u, dict) and u.get("url"):
            mem = u.get("member") or []
            ent = {"url": u["url"], "member": [mem] if isinstance(mem, str) else list(mem)}  # 文字列1件の旧形式も配列にそろえる
            if "with" in u:  # 空配列も残す（更新時の「同写りを消す」指定。保存するときは merge_sns が取り除く）
                ent["with"] = [u["with"]] if isinstance(u["with"], str) else list(u["with"] or [])
            if "tags" in u:  # 空配列も残す（更新時の「tagsを消す」指定。保存するときは merge_sns が取り除く）
                ent["tags"] = [u["tags"]] if isinstance(u["tags"], str) else list(u["tags"] or [])
            out.append(ent)
    return out


def merge_sns(current, incoming):
    """sns: typeごとに urls をまとめる。同じtypeがあれば urls に追記、無ければ新しい要素を追加する。
    同じURLがあれば重ねず、新しい入力にmember（配列）があれば上書きする（空なら既存のmemberを残す）"""
    merged = []
    for e in (current if isinstance(current, list) else []):
        if isinstance(e, dict) and e.get("type"):
            merged.append({"type": e["type"], "urls": _sns_urls(e)})
    for e in incoming:
        if not (isinstance(e, dict) and e.get("type")):
            continue
        tgt = next((m for m in merged if m["type"] == e["type"]), None)
        if tgt is None:
            tgt = {"type": e["type"], "urls": []}
            merged.append(tgt)
        for u in _sns_urls(e):
            same = next((x for x in tgt["urls"] if x["url"] == u["url"]), None)
            if same is None:
                if not u.get("with"):
                    u.pop("with", None)  # 空の with は保存しない
                if not u.get("tags"):
                    u.pop("tags", None)  # 空の tags も保存しない
                tgt["urls"].append(u)
            else:
                if u["member"]:
                    same["member"] = u["member"]
                if "with" in u:
                    if u["with"]:
                        same["with"] = u["with"]  # 同写りも、新しい入力があれば置き換える
                    else:
                        same.pop("with", None)  # `+-`（空配列）は既存の同写りを消す。指定がなければ既存を残す
                if "tags" in u:
                    if u["tags"]:
                        same["tags"] = u["tags"]  # リンクのtagsは、新しい入力があれば置き換える
                    else:
                        same.pop("tags", None)  # `-`（空配列）は既存のtagsを消す。指定がなければ既存を残す
    return merged


TAGS_REPLACE = "="  # tagsの先頭にこれがあれば、既存tagsを「入力順そのまま」で置き換える（helperが並べ替え・入れ替えのときに付ける）


def split_removals(key, v):
    """tags / sns の入力を (追加分, 個別削除の指定) に分ける。
    tags: `-タグ名` が削除指定。sns: {"_remove": URL} が削除指定（issue_to_json.py が `-URL` から作る）"""
    if key == "tags":
        adds = [t for t in v if not (isinstance(t, str) and (t == TAGS_REPLACE or (t.startswith("-") and t[1:].strip())))]
        removes = [t[1:].strip() for t in v if isinstance(t, str) and t.startswith("-") and t[1:].strip()]
    else:
        adds = [e for e in v if not (isinstance(e, dict) and "_remove" in e)]
        removes = [e["_remove"] for e in v if isinstance(e, dict) and e.get("_remove")]
    return adds, removes


def apply_removals(record, key, removes):
    """個別削除を適用する。空になったら属性ごと取り除く。戻り値: 見つからなかった指定のリスト"""
    cur = record.get(key)
    missing = []
    if key == "tags":
        have = cur if isinstance(cur, list) else []
        missing = [r for r in removes if r not in have]
        left = [t for t in have if t not in removes]
    else:
        left, found = [], set()
        for e in (cur if isinstance(cur, list) else []):
            if not (isinstance(e, dict) and e.get("type")):
                continue
            urls = []
            for u in _sns_urls(e):
                if u["url"] in removes:
                    found.add(u["url"])
                else:
                    urls.append(u)
            if urls:  # URLが空になったtypeは取り除く
                left.append({"type": e["type"], "urls": urls})
        missing = [r for r in removes if r not in found]
    if left:
        record[key] = left
    else:
        record.pop(key, None)
    for r in missing:
        print(f"【注意】{key} の削除指定が既存の値にありませんでした: {r}")
    return missing


def sns_members(sns):
    """snsの全URLに書かれたmember(投稿者)のコード（重複なし・出てきた順。groupsと連動する対象）。with(同写り)は対象外"""
    out = []
    for e in (sns if isinstance(sns, list) else []):
        if isinstance(e, dict):
            for u in _sns_urls(e):
                for m in u["member"]:
                    if m not in out:
                        out.append(m)
    return out


def order_groups(items):
    """G2 / L2 のメンバーが入っていればグループのコード(G2 / L2)を足し、フォームの並び順にそろえる（それ以外は後ろ。STFなど）"""
    has = set(items)
    if any(m in has for m in G2_OPTIONS[1:]):
        has.add("G2")
    if any(m in has for m in L2_OPTIONS[1:]):
        has.add("L2")
    ordered = [o for o in G2_OPTIONS if o in has] + [o for o in L2_OPTIONS if o in has]
    return ordered + [x for x in dict.fromkeys(items) if x not in ordered]


def add_member_groups(groups, members):
    """groups に、まだ入っていない member（とそのグループのコード）を足す"""
    return order_groups(list(groups or []) + [m for m in members if m not in (groups or [])])


def apply_songs_patch(existing, ops, label=""):
    """曲目の個別変更。ops は {"op": update/insert/delete, "order": N, title/type/original/notes} のリスト（書いた順に適用）。
    update: 指定した項目だけ書き換える / insert: N番に挿入しN番以降を+1 / delete: N番を削除しN番以降を-1。
    再編集で同じ操作がもう一度流れても二重にならないよう、insert は同じ曲名がすでにN番にあれば何もせず、delete は曲名が一致したときだけ削除する"""
    songs = [dict(x) for x in (existing.get("songs") or []) if isinstance(x, dict)]
    def find(n):
        return next((i for i, x in enumerate(songs) if x.get("order") == n), None)
    for op in ops:
        n, kind = op.get("order"), op.get("op")
        if op.get("unordered"):  # 順番なしの曲（orderを持たない曲）: 挿入は末尾に追加、削除は曲名が一致する最初の1曲
            same = next((k for k, x in enumerate(songs) if not isinstance(x.get("order"), int) and x.get("title") == op.get("title")), None)
            if kind == "insert":
                if same is None:
                    songs.append({"title": op.get("title", ""), "type": op.get("type", "song"),
                                  "original": op.get("original", ""), "notes": op.get("notes", ""),
                                  **({"member": op["member"]} if op.get("member") else {})})
            elif kind == "delete":
                if same is None:
                    NOTICES.append(f"- **setlist**: {label} に順番なしの曲 `{op.get('title')}` がないため削除できませんでした")
                else:
                    del songs[same]
            continue
        i = find(n)
        where = f"{label} の {n}番"
        if kind == "update":
            if i is None:
                NOTICES.append(f"- **setlist**: {where} の曲がないため更新できませんでした")
                continue
            for k in ("title", "type", "original", "notes"):
                if k in op:
                    songs[i][k] = op[k]
            if "member" in op:  # [] は消去
                if op["member"]:
                    songs[i]["member"] = op["member"]
                else:
                    songs[i].pop("member", None)
        elif kind == "insert":
            if i is not None and songs[i].get("title") == op.get("title"):
                continue  # 反映済み（同じIssueの再編集）
            for x in songs:
                if isinstance(x.get("order"), int) and x["order"] >= n:
                    x["order"] += 1
            songs.append({"order": n, "title": op.get("title", ""), "type": op.get("type", "song"),
                          "original": op.get("original", ""), "notes": op.get("notes", "")})
            if op.get("member"):
                songs[-1]["member"] = op["member"]
        elif kind == "move":
            to = op.get("to")
            if i is None:
                NOTICES.append(f"- **setlist**: {where} の曲がないため移動できませんでした")
                continue
            if op.get("title") and songs[i].get("title") != op["title"]:
                NOTICES.append(f"- **setlist**: {where} は `{songs[i].get('title')}` で、指定の曲名 `{op['title']}` と違うため移動しませんでした")
                continue
            x = songs.pop(i)
            for y in songs:
                if isinstance(y.get("order"), int) and y["order"] > n:
                    y["order"] -= 1
            for y in songs:
                if isinstance(y.get("order"), int) and y["order"] >= to:
                    y["order"] += 1
            x["order"] = to
            songs.append(x)
        elif kind == "delete":
            if i is None:
                NOTICES.append(f"- **setlist**: {where} の曲がないため削除できませんでした")
                continue
            if op.get("title") and songs[i].get("title") != op["title"]:
                NOTICES.append(f"- **setlist**: {where} は `{songs[i].get('title')}` で、指定の曲名 `{op['title']}` と違うため削除しませんでした")
                continue
            del songs[i]
            for x in songs:
                if isinstance(x.get("order"), int) and x["order"] > n:
                    x["order"] -= 1
    songs.sort(key=lambda x: x["order"] if isinstance(x.get("order"), int) else 10**9)
    if songs:
        existing["songs"] = songs
    else:
        existing.pop("songs", None)


def apply_update(target, existing, new_item):
    """空の項目は既存値を残す。値が !clear の項目だけ消す。append_lists の項目は既存値に追記する。
    tags / sns は個別削除（`-タグ名` / `-URL`）も受け付ける（追記のあとに適用する）"""
    removals = {}
    new_item = dict(new_item)
    patch = new_item.pop("songs_patch", None) if target["name"] == "setlist" else None
    replace_tags = isinstance(new_item.get("tags"), list) and TAGS_REPLACE in new_item["tags"]
    for k in ("tags", "sns"):
        if isinstance(new_item.get(k), list) and not is_clear(new_item[k]):
            new_item[k], removals[k] = split_removals(k, new_item[k])
    if replace_tags:
        removals.pop("tags", None)  # 置き換えでは個別削除は使わない（入力にないタグは消える）
        ordered = list(dict.fromkeys(t for t in new_item.pop("tags") if isinstance(t, str) and t.strip()))
        if ordered:
            existing["tags"] = ordered  # 入力順のまま登録（表示もこの順）
        else:
            existing.pop("tags", None)
    for k, v in new_item.items():
        if k in target["key_fields"]:
            continue
        if is_clear(v):
            if k in target["clear_to_empty_list"]:
                existing[k] = []
            else:
                existing.pop(k, None)
            continue
        if is_blank(v):
            continue
        if k == "sns" and isinstance(v, list):
            existing[k] = merge_sns(existing.get(k), v)
            continue
        if k in target.get("append_lists", []) and isinstance(v, list):
            merged = existing[k] if isinstance(existing.get(k), list) else []
            merged = list(merged)
            for t in v:
                if t not in merged:  # 既にあるものは重ねない（Issueの再編集でも増えない）
                    merged.append(t)
            existing[k] = merged
            continue
        existing[k] = v
    for k, rem in removals.items():
        if rem:
            apply_removals(existing, k, rem)
    if target["name"] == "logs" and "sns" in new_item:
        sync_groups_with_sns(existing, new_item)
    if isinstance(patch, list) and patch:
        apply_songs_patch(existing, patch, existing.get("setlistid", ""))  # 曲目全体の置き換えがあれば、そのあとに適用する


def sync_groups_with_sns(existing, new_item):
    """このIssueで追加・変更したsnsのmember(投稿者)を、groups に無ければ足す（そのグループのコード G2 / L2 も）。
    groups を消す指定と同時でも足す。with(同写り)は対象外。snsからmemberが外れても、groups からは外さない（足すだけ）"""
    sns_in = new_item.get("sns")
    incoming = sns_members(sns_in) if isinstance(sns_in, list) and not is_clear(sns_in) else []
    if not incoming:
        return
    groups = existing.get("groups") if isinstance(existing.get("groups"), list) else []
    new_groups = add_member_groups(groups, incoming)
    if new_groups != groups:
        existing["groups"] = new_groups


def finalize_new(target, item, main_data):
    """新規レコードの検証と既定値の補完。不正なら None"""
    name = target["name"]

    if name == "logs":
        date = item.get("date", "")
        contents = item.get("contents", "") or "ETC"  # 未選択ならETC
        time = item.get("time", "")
        if not re.fullmatch(r"\d{8}", date):
            print(f"【スキップ】logsの新規追加には8桁のdateが必要です: {item}")
            return None
        item["contents"] = contents
        if time and not re.fullmatch(r"\d{4}", time):
            print(f"【スキップ】timeは4桁の数字で指定してください: {item}")
            return None
        item["time"] = time  # 空欄ならそのまま空で登録する(0000には補完しない)
        autofill_setlistid(item)  # LIVE で setlistid 未入力なら date+time を登録
        members = sns_members(item.get("sns"))
        if item.get("groups"):
            if members:
                item["groups"] = add_member_groups(item["groups"], members)  # 入力された groups に、snsのmemberも足す(withは対象外)
        elif members:
            item["groups"] = add_member_groups([], members)  # groups 未入力でsnsにmemberがあれば、既定の G2, L2 ではなくmemberのグループにする
        elif not item.get("ref"):
            item["groups"] = list(DEFAULT_GROUPS)  # 参照型(ref)は groups を持たず、参照元の値を使う
        if not item.get("logid"):
            item["logid"] = generate_logid(item, main_data)

    elif name == "setlist":
        if not re.fullmatch(r"\d{12}", item.get("setlistid", "")):
            print(f"【スキップ】setlistidは12桁の数字で指定してください: {item}")
            return None
        if not item.get("artist") or not item.get("title"):
            print(f"【スキップ】setlistの新規追加にはartistとtitleが必要です: {item}")
            return None
        # member は artist が Girls² / Laki のときだけ既定値を補完（それ以外は属性を作らない）
        # 「Girls², Laki」のように複数の場合は、該当分を合わせる（G2, L2）
        if "member" not in item:
            default_member = []
            for a in re.split(r"\s*[,、×]\s*", item["artist"]):
                default_member += DEFAULT_MEMBERS.get(a.strip(), [])
            if default_member:
                item["member"] = default_member
        # venue / songs は空なら属性を作らない

    elif name == "albums":
        if not album_type_ok(item.get("type")):
            print(f"【スキップ】albumsのtypeが不正です(1〜30文字の小文字、改行と | は不可): {item}")
            return None
        if item.get("date") and not re.fullmatch(r"\d{8}", str(item["date"])):
            print(f"【スキップ】albumsのdateは8桁の数字で指定してください: {item}")
            return None

    return reorder(target, item)


def clean_new(item):
    """新規用: 空値・!clear・内部用キー(_始まり)・曲目の個別変更を取り除く"""
    out = {}
    for k, v in item.items():
        if k.startswith("_") or k == "songs_patch" or is_blank(v) or is_clear(v):
            continue
        if k in ("tags", "sns") and isinstance(v, list):
            v = split_removals(k, v)[0]  # 新規では個別削除の指定は無視する
            if not v:
                continue
        out[k] = v
    return out


def apply_delete(target, main_data, item, issue_map):
    """識別キーが一致するレコードを削除する。戻り値: deleted / notfound / conflict / invalid"""
    key = key_of(target, item)
    label = "+".join(target["key_fields"])
    if key is None:
        print(f"【スキップ】削除には識別キー({label})が必要です: {item}")
        return "invalid"
    shown = " / ".join(str(v) for v in key)
    matches = [i for i, e in enumerate(main_data) if key_of(target, e) == key]
    if len(matches) > 1:
        print(f"【警告】{key} がメインファイルに複数存在するため競合を避けて削除をスキップします")
        NOTICES.append(f"- **{target['name']}**: `{shown}` が複数存在するため削除できませんでした")
        return "conflict"
    if not matches:
        print(f"【スキップ】削除対象が見つかりません({label}: {shown})")
        NOTICES.append(f"- **{target['name']}**: 削除対象が見つかりませんでした（{label}: `{shown}`）")
        return "notfound"
    if target["name"] == "logs":
        for e in linked_annivs(main_data, key[0]):
            main_data.remove(e)
            print(f"【削除】ANNIVERSARY（参照）: {e.get('logid')}")
            NOTICES.append(f"- **logs**: `{shown}` を参照していた ANNIVERSARY `{e.get('logid')}` も一緒に削除しました")
        matches = [i for i, e in enumerate(main_data) if key_of(target, e) == key]
    del main_data[matches[0]]
    if target["name"] in ("logs", "setlist"):
        # 削除したlogid / setlistid を指すIssue対応を消す（残すと、元Issueの再編集で存在しないlogidの更新扱いになるため）
        for iss in [k for k, v in issue_map.items() if v == key[0]]:
            del issue_map[iss]
    print(f"【削除】{target['name']}: {shown}")
    return "deleted"


def apply_copy(target, main_data, src_id, item, issue, issue_map):
    """logid(src_id)のレコードをコピーして新規登録する。入力された項目だけ上書きし、!clear の項目はコピーしない。
    戻り値: added / notfound / conflict / invalid"""
    src = [e for e in main_data if e.get("logid") == src_id]
    if not src:
        print(f"【スキップ】コピー元のlogidが見つかりません: {src_id}")
        NOTICES.append(f"- **logs**: コピー元が見つかりませんでした（logid: `{src_id}`）")
        return "notfound"
    if len(src) > 1:
        print(f"【警告】コピー元 {src_id} が複数存在するためスキップします")
        NOTICES.append(f"- **logs**: コピー元 `{src_id}` が複数存在するためコピーできませんでした")
        return "conflict"

    new = copy.deepcopy(src[0])
    new.pop("logid", None)  # 新しいlogidを発行する
    overrides = {k: v for k, v in item.items() if not k.startswith("_") and k != "logid"}
    for k, v in overrides.items():
        if is_clear(v):
            new.pop(k, None)
        elif not is_blank(v):
            if k in ("tags", "sns") and isinstance(v, list):
                adds, rems = split_removals(k, v)
                if adds:
                    new[k] = adds  # tags / groups なども、コピーでは追記ではなく入力値で置き換える
                if rems:
                    apply_removals(new, k, rems)  # 個別削除はコピーした値から取り除く
            else:
                new[k] = v  # tags / groups なども、コピーでは追記ではなく入力値で置き換える
    # LIVE: date / time を変えたときは、コピー元の setlistid は引き継がず date+time で振り直す（setlistid 入力時はそれを優先）
    if new.get("contents") in SETLISTID_CONTENTS and "setlistid" not in overrides and ("date" in overrides or "time" in overrides):
        new.pop("setlistid", None)

    new_item = finalize_new(target, new, main_data)
    if new_item is None:
        return "invalid"
    if is_clear(overrides.get("setlistid")):
        new_item.pop("setlistid", None)  # 明示的に消す指定のときは自動補完もしない
    if issue:
        issue_map[issue] = new_item["logid"]
    main_data.append(new_item)
    print(f"【コピー】logs: {src_id} -> {new_item['logid']}")
    return "added"


def apply_copy_setlist(target, main_data, src_id, item, issue, issue_map):
    """setlistid(src_id)のレコードを、新しいsetlistid(item["setlistid"])へコピーして新規登録する。
    入力された項目だけ上書きし、空の項目（曲目・memberなど）はコピー元を引き継ぐ。!clear の項目はコピーしない。
    新しいIDがすでに存在するときは、上書きせずに止める（Issueにコメント）。
    同じIssueの再編集では、前回のコピー先を取り除いて作り直す。戻り値: added / notfound / conflict / invalid"""
    new_id = item.get("setlistid", "")
    if not re.fullmatch(r"\d{12}", new_id):
        print(f"【スキップ】コピー先のsetlistidは12桁の数字で指定してください: {item}")
        return "invalid"
    src = [e for e in main_data if e.get("setlistid") == src_id]
    if not src:
        print(f"【スキップ】コピー元のsetlistidが見つかりません: {src_id}")
        NOTICES.append(f"- **setlist**: コピー元が見つかりませんでした（setlistid: `{src_id}`）")
        return "notfound"
    if len(src) > 1:
        print(f"【警告】コピー元 {src_id} が複数存在するためスキップします")
        NOTICES.append(f"- **setlist**: コピー元 `{src_id}` が複数存在するためコピーできませんでした")
        return "conflict"
    prev = issue_map.get(issue) if issue else None  # 同じIssueが前回作ったコピー先
    clash = [e for e in main_data if e.get("setlistid") == new_id and new_id != prev]
    if clash:
        print(f"【スキップ】コピー先の setlistid {new_id} はすでに存在します")
        NOTICES.append(f"- **setlist**: コピー先の setlistid `{new_id}` はすでに存在するため、コピーしませんでした（上書きしません）")
        return "conflict"

    new = copy.deepcopy(src[0])
    patch = item.get("songs_patch")
    overrides = {k: v for k, v in item.items() if not k.startswith("_") and k not in ("setlistid", "songs_patch")}
    for k, v in overrides.items():
        if is_clear(v):
            new.pop(k, None)
        elif not is_blank(v):
            new[k] = v  # songs / member なども、コピーでは入力値で置き換える
    new["setlistid"] = new_id
    if isinstance(patch, list) and patch:
        apply_songs_patch(new, patch, new_id)  # コピーした曲目に個別変更を適用する
    new_item = finalize_new(target, new, main_data)
    if new_item is None:
        return "invalid"
    if prev:
        main_data[:] = [e for e in main_data if e.get("setlistid") != prev]  # 前回のコピー先を取り除いて作り直す
    if issue:
        issue_map[issue] = new_id
    main_data.append(new_item)
    print(f"【コピー】setlist: {src_id} -> {new_id}")
    return "added"


REPEAT_DROP = ("date", "title", "logid", "setlistid", "map")  # 繰り返し登録で、フォームの値をそのまま引き継がない項目(url / sns / display_pc / display_sp は引き継ぐ。display_pc / display_sp は回ごとに title と同じ規則で変える)


def bump_number(title, i):
    """title の最後の `#数字` を +i する（0詰めの桁数は保つ）。`#数字` がなければそのまま"""
    ms = list(re.finditer(r"#(\d+)", title or ""))
    if not ms or i == 0:
        return title
    m = ms[-1]
    num = str(int(m.group(1)) + i).zfill(len(m.group(1)))
    return title[:m.start(1)] + num + title[m.end(1):]


def apply_repeat(target, main_data, item, repeat, issue, issue_map, anniv=False, anniv_sx=""):
    """繰り返し登録: repeat（1行1回の {"date", "time"?, "title"?, "contents"?, "url"?, "display_sp"?}）ごとに logs を登録する。
    title は最初の回の title の `#数字` を回ごとに +1（行に title があればそれを優先）。time / contents / url / display_sp は行に指定があればそれを使う。
    フォームの url / sns は全回に引き継ぐ。display_pc / display_sp は、行に title があればその title の「フォームの title より後ろの部分」を足し、なければ `#数字` を回ごとに +1 する（フォームで空にした項目は付けない）。map は引き継がない(通知もしない)。
    同じIssueの再編集は、前回の登録分を同じ順番で更新し、増えた回は追加、減った回は削除する（logid は変わらない）。
    すでに同じ date + time + contents + title の行があるときは、その回は登録しない。戻り値: added / updated / invalid"""
    base = {k: v for k, v in item.items() if not k.startswith("_") and k not in REPEAT_DROP}
    title0 = item.get("title", "")
    prev = issue_map.get(issue) if issue else None
    prev = list(prev) if isinstance(prev, list) else []
    ids, added, updated = [], 0, 0
    for i, occ in enumerate(repeat[:REPEAT_LIMIT]):
        rec = copy.deepcopy(base)  # sns など入れ子の値を回ごとに別物にする
        rec["date"] = occ.get("date", "")
        rec["title"] = occ.get("title") or bump_number(title0, i)
        for k in ("display_pc", "display_sp"):  # フォームの値を引き継ぐ。空(または !clear)にした項目は付けない
            v0 = item.get(k)
            if is_blank(v0) or is_clear(v0) or not isinstance(v0, str):
                rec.pop(k, None)
            elif occ.get("title") and title0 and occ["title"].startswith(title0):
                rec[k] = v0 + occ["title"][len(title0):]  # 行の title がフォームの title の後ろに足した部分(締切・地域名など)を同じように足す
            elif occ.get("title"):
                rec[k] = v0
            else:
                rec[k] = bump_number(v0, i)  # title と同じく #数字 を回ごとに +1
        if "time" in occ:
            rec["time"] = occ["time"]  # 行ごとの時刻（空文字 = 時刻なし）
        for k in ("contents", "url", "display_sp", "map", "venue", "setlistid"):
            if occ.get(k):
                rec[k] = occ[k]  # 行ごとの contents / URL / map / venue / setlistid
        if occ.get("tags"):
            rec["tags"] = list(dict.fromkeys(list(rec.get("tags") or []) + list(occ["tags"])))  # 行ごとのtagsはフォームのtagsに足す
        row = None
        if i < len(prev) and prev[i]:
            row = next((e for e in main_data if e.get("logid") == prev[i]), None)
        if row is not None:
            apply_update(target, row, dict(rec))
            autofill_setlistid(row)
            main_data[main_data.index(row)] = reorder(target, row)
            ids.append(prev[i])
            updated += 1
            sync_anniv_dates(main_data, prev[i])
            if anniv:
                ensure_anniversary(main_data, prev[i], anniv_sx)
            continue
        dup = [e for e in main_data if e.get("date") == rec["date"] and (e.get("time") or "") == (rec.get("time") or "")
               and e.get("contents") == (rec.get("contents") or "ETC") and e.get("title") == rec["title"]]
        if dup:
            NOTICES.append(f"- **logs**: {rec['date']} `{rec['title']}` はすでにあるため登録しませんでした")
            ids.append("")
            continue
        new_item = finalize_new(target, clean_new(rec), main_data)
        if new_item is None:
            ids.append("")
            continue
        main_data.append(new_item)
        ids.append(new_item["logid"])
        added += 1
        if anniv:
            ensure_anniversary(main_data, new_item["logid"], anniv_sx)
    for old in prev[len(repeat[:REPEAT_LIMIT]):]:  # 減った回を取り除く（参照している記念日も一緒に）
        if old:
            main_data[:] = [e for e in main_data if e.get("logid") != old and e.get("ref") != old]
    if len(repeat) > REPEAT_LIMIT:
        NOTICES.append(f"- **logs**: 繰り返し登録は{REPEAT_LIMIT}件までです。{len(repeat) - REPEAT_LIMIT}件は登録しませんでした")
    if issue:
        issue_map[issue] = ids
    print(f"【繰り返し】logs: 追加 {added} 件 / 更新 {updated} 件")
    return "added" if added else "updated" if updated else "invalid"


# albums の処理で logs.json の albumid も書き換えるため、albums の処理中だけ logs を読み込んで持つ
LOGS_CTX = {"data": None, "changed": False}
ALBUM_TYPES_OK = ("album", "mini album", "ep", "single", "musiccard", "digital", "dvd", "blu-ray")  # 候補。typeは自由入力も可


ALBUM_ID_RE = re.compile(r"[0-9a-f]{12}")


def apply_album(target, main_data, raw):
    """albums 1件の登録 / 更新 / 削除。識別は id 優先(なければ title + type)。
    _logids(紐づけるlogsのlogid)があれば、その行の albumid を設定し、リストにない行の albumid は外す。
    戻り値: added / updated / deleted / notfound / conflict / invalid"""
    item = dict(raw)
    delete = bool(item.pop("_delete", False))
    logids = item.pop("_logids", None)
    item.pop("_issue", None)
    aid = str(item.get("id") or "").strip().lower()
    key = key_of(target, item)
    if aid and not ALBUM_ID_RE.fullmatch(aid):
        print(f"【スキップ】albumsのidは12桁の英数字(0-9 a-f)で指定してください: {item}")
        return "invalid"
    by_id = [e for e in main_data if aid and e.get("id") == aid]
    by_key = [e for e in main_data if key is not None and key_of(target, e) == key]
    if len(by_id) > 1 or (not by_id and len(by_key) > 1):
        print(f"【警告】albums が複数一致するため競合を避けてスキップします: {aid or key}")
        return "conflict"
    existing = by_id[0] if by_id else (by_key[0] if len(by_key) == 1 else None)
    if existing is not None and aid and existing.get("id") and existing["id"] != aid:
        print(f"【スキップ】同じtitle+typeの盤が別のidで存在します: {key}")
        NOTICES.append(f"- **albums**: `{' / '.join(str(v) for v in key or ())}` はすでに別のidで登録されています")
        return "conflict"
    logs = LOGS_CTX["data"]

    def unlink(album_id, keep=()):
        n = 0
        for r in logs:
            if r.get("albumid") == album_id and r.get("logid") not in keep:
                r.pop("albumid", None)
                n += 1
        if n:
            LOGS_CTX["changed"] = True

    if delete:
        if existing is None:
            print(f"【スキップ】削除対象のalbumsが見つかりません: {aid or key}")
            NOTICES.append(f"- **albums**: 削除対象が見つかりませんでした（{aid or ' / '.join(str(v) for v in key or ())}）")
            return "notfound"
        if existing.get("id"):
            unlink(existing["id"])
        main_data.remove(existing)
        print(f"【削除】albums: {existing.get('title')}")
        return "deleted"

    if existing is None:
        if key is None:
            print(f"【スキップ】albumsには title と type が必要です: {item}")
            return "invalid"
        new_item = finalize_new(target, clean_new(item), main_data)
        if new_item is None:
            return "invalid"
        ids = {e.get("id") for e in main_data}
        if not new_item.get("id"):
            while True:
                nid = uuid.uuid4().hex[:LOGID_LENGTH]
                if nid not in ids:
                    break
            new_item["id"] = nid
        new_item = reorder(target, new_item)
        main_data.append(new_item)
        existing, res = new_item, "added"
    else:
        # title / type の変更も許す(id一致のとき)。変更先が別の盤と重なる場合は何もしない
        nk = key_of(target, item)
        if nk is not None and nk != key_of(target, existing) and any(e is not existing and key_of(target, e) == nk for e in main_data):
            print(f"【スキップ】変更後のtitle+typeが別の盤と重なります: {nk}")
            NOTICES.append(f"- **albums**: 変更後の `{' / '.join(str(v) for v in nk)}` はすでに別の盤として存在します")
            return "conflict"
        for k in ("title", "type"):
            if item.get(k):
                existing[k] = item[k]
        if not album_type_ok(existing.get("type")):
            print(f"【スキップ】albumsのtypeが不正です: {existing.get('type')}")
            return "invalid"
        upd = {k: v for k, v in item.items() if k not in ("id", "title", "type")}
        apply_update(target, existing, upd)
        if not existing.get("id"):
            existing["id"] = aid or uuid.uuid4().hex[:LOGID_LENGTH]
        existing_pos = main_data.index(existing)
        main_data[existing_pos] = reorder(target, existing)
        existing = main_data[existing_pos]
        res = "updated"
    if isinstance(logids, list) and logs is not None:
        album_id = existing["id"]
        for lid in logids:
            rows = [r for r in logs if r.get("logid") == lid]
            if not rows:
                NOTICES.append(f"- **albums**: logid `{lid}` が見つかりません（紐づけできませんでした）")
                continue
            if rows[0].get("albumid") != album_id:
                rows[0]["albumid"] = album_id
                LOGS_CTX["changed"] = True
        unlink(album_id, keep=set(logids))
    return res


def apply_item(target, main_data, raw, issue_map):
    try:
        return _apply_item(target, main_data, raw, issue_map)
    finally:
        _FORCE_CUR[0] = False  # 1項目ごとに戻す(ほかの処理に持ち越さない)


def _apply_item(target, main_data, raw, issue_map):
    """戻り値: added / updated / deleted / notfound / conflict / invalid"""
    name = target["name"]
    if name == "albums":
        return apply_album(target, main_data, raw)
    item = dict(raw)
    issue = str(item.pop("_issue", "") or "")
    anniv = bool(item.pop("_anniversary", False)) if name == "logs" else False
    anniv_sx = item.pop("_anniv_suffix", "") if name == "logs" else ""
    _FORCE_CUR[0] = bool(item.pop("_sns_include", False)) if name == "logs" else False

    if item.pop("_delete", False):
        return apply_delete(target, main_data, item, issue_map)

    repeat = item.pop("_repeat", None) if name == "logs" else None
    if isinstance(repeat, list) and repeat and not item.get("_copy_from"):
        return apply_repeat(target, main_data, item, repeat, issue, issue_map, anniv, anniv_sx)

    if name == "setlist" and item.get("_copy_from"):
        src_id = item.pop("_copy_from")
        return apply_copy_setlist(target, main_data, src_id, item, issue, issue_map)

    # コピー指定: 初回はコピー元から新規登録。同じIssueの再編集は、発行済みの複製を更新する
    copy_from = item.pop("_copy_from", "") if name == "logs" else ""
    if copy_from:
        if not (issue and issue in issue_map):
            res = apply_copy(target, main_data, copy_from, item, issue, issue_map)
            if anniv and res == "added" and isinstance(issue_map.get(issue), str):
                ensure_anniversary(main_data, issue_map[issue], anniv_sx)
            return res
        item["logid"] = issue_map[issue]

    # 同じIssueの再編集は、発行済みlogidの更新として扱う
    if name == "logs" and not item.get("logid") and issue and isinstance(issue_map.get(issue), str):
        item["logid"] = issue_map[issue]

    key = key_of(target, item)
    can_generate = name == "logs" and not item.get("logid")
    if key is None and not can_generate:
        print(f"【スキップ】識別キー({'+'.join(target['key_fields'])})がありません: {item}")
        return "invalid"

    if key is not None:
        matches = [i for i, e in enumerate(main_data) if key_of(target, e) == key]
        if len(matches) > 1:
            print(f"【警告】{key} がメインファイルに複数存在するため競合を避けてスキップします")
            return "conflict"
        if len(matches) == 1:
            if name == "logs" and item.get("contents") in ANNIV_BLOCKED and linked_annivs(main_data, key[0]):
                print(f"【スキップ】ANNIVERSARYが参照しているため contents を変更できません: {key[0]}")
                NOTICES.append(f"- **logs**: `{key[0]}` は ANNIVERSARY から参照されているため、contents を ANNIVERSARY / BIRTHDAY には変更できません")
                return "invalid"
            apply_update(target, main_data[matches[0]], item)
            if name == "logs":
                sync_anniv_dates(main_data, key[0])
                if anniv:
                    ensure_anniversary(main_data, key[0], anniv_sx)
            if name == "logs":
                autofill_setlistid(main_data[matches[0]], explicit_clear=is_clear(item.get("setlistid")))
            # 更新で属性が追加された場合も、決まった並び順の位置に入るよう整える
            main_data[matches[0]] = reorder(target, main_data[matches[0]])
            return "updated"

    # 日記(ファンクラブ)は1投稿=1URL。同じURLの日記があれば新規登録しない
    url = str(item.get("url") or "").strip()
    if name == "logs" and item.get("contents") == "DIARY" and url.startswith("https://girls2-fc.jp/page/") \
            and any(e.get("contents") == "DIARY" and str(e.get("url") or "").strip() == url for e in main_data):
        NOTICES.append(f"- **logs**: `{url}` の日記はすでにあるため登録しませんでした")
        return "conflict"

    new_item = finalize_new(target, clean_new(item), main_data)
    if new_item is None:
        return "invalid"
    if name == "logs" and issue:
        issue_map[issue] = new_item["logid"]
    main_data.append(new_item)
    if anniv and name == "logs":
        ensure_anniversary(main_data, new_item["logid"], anniv_sx)
    return "added"


def _bulk_tags(obj, bulk):
    """obj(logsの行 / snsの1リンク)の tags に bulk の replace / add / remove を当てる。変わったら True"""
    op = bulk.get("op")
    tags = obj.get("tags") if isinstance(obj.get("tags"), list) else []
    if op == "replace":
        old, new = bulk.get("from"), bulk.get("to")
        if old not in tags:
            return False
        obj["tags"] = list(dict.fromkeys(new if t == old else t for t in tags))
        return True
    if op == "add":
        v = bulk.get("value")
        if not v or v in tags:
            return False
        obj["tags"] = tags + [v]
        return True
    v = bulk.get("value")  # remove
    if v not in tags:
        return False
    out = [t for t in tags if t != v]
    if out:
        obj["tags"] = out
    else:
        obj.pop("tags", None)
    return True


G2_ORDER = ["G2", "YZH", "MMK", "MSK", "YOK", "KUR", "MNM", "KIR", "TOA", "RAN"]
L2_ORDER = ["L2", "RIN", "TBK", "HIR", "YUW", "KAN", "RRK", "AKR", "KIK", "YUR"]


def _bulk_group_codes(codes, action, frm, to, header):
    """groups / relations のコード配列に add / remove / replace を当てた新しい配列を返す。
    replace は「from のどれかが入っている行」で from を外して to を足す。header=True(groups)のときは、メンバーが入っていれば G2 / L2 も足す。
    並びはフォームの並び順(G2 とメンバー → L2 とメンバー → それ以外)"""
    cur = [c for c in codes if isinstance(c, str)]
    if action == "add":
        new = cur + [c for c in to if c not in cur]
    elif action == "remove":
        new = [c for c in cur if c not in frm]
    else:  # replace
        if not any(c in cur for c in frm):
            return cur
        new = [c for c in cur if c not in frm]
        new += [c for c in to if c not in new]
    if header and action != "remove":
        for head, order in (("G2", G2_ORDER), ("L2", L2_ORDER)):
            if head not in new and any(c in new for c in order[1:]):
                new.append(head)
    ordered = [o for o in G2_ORDER + L2_ORDER if o in new]
    return ordered + [c for c in new if c not in ordered]


def apply_bulk_groups(target, main_data, bulk):
    """bulk の groups / member の変更: 行の groups / relations にコードを add / remove / replace する。戻り値: 変わった行数"""
    ids, action = bulk.get("ids"), bulk.get("action")
    frm = [c for c in (bulk.get("from") or []) if isinstance(c, str)]
    to = [c for c in (bulk.get("to") or []) if isinstance(c, str)]
    tgt = bulk.get("target") if bulk.get("target") in ("groups", "relations", "both") else "groups"
    if not isinstance(ids, list) or not ids or len(ids) > 100 or action not in ("add", "remove", "replace"):
        print("【スキップ】bulk: 対象が不正です（1〜100件）")
        return 0
    by_id = {}
    for r in main_data:
        if isinstance(r, dict) and r.get("logid"):
            by_id.setdefault(r["logid"], []).append(r)
    changed, missing, emptied = 0, [], []
    for lid in ids:
        rows = by_id.get(lid, [])
        if len(rows) != 1:
            missing.append(lid)
            continue
        row, did = rows[0], False
        for field in (("groups", "relations") if tgt == "both" else (tgt,)):
            old = row.get(field) if isinstance(row.get(field), list) else []
            new = _bulk_group_codes(old, action, frm, to, field == "groups")
            if new == old:
                continue
            if not new and field == "groups":
                emptied.append(lid)  # groups を空にはしない
                continue
            if new:
                row[field] = new
            else:
                row.pop(field, None)
            did = True
        if not did:
            continue
        main_data[main_data.index(row)] = reorder(target, row)
        changed += 1
    if missing:
        NOTICES.append("- **logs bulk**: 見つからない logid があります（" + ", ".join("`" + m + "`" for m in missing[:10]) + (" ..." if len(missing) > 10 else "") + "）")
    if emptied:
        NOTICES.append("- **logs bulk**: groups が空になるため変えなかった行があります（" + ", ".join("`" + b + "`" for b in emptied[:10]) + "）")
    return changed


def apply_bulk(target, main_data, bulk):
    """bulk変更(logsのみ): tags の置換 / 追加 / 削除、contents の変更、title / display_pc / display_sp(選んだ欄)の文字列置換、url の一部置換。戻り値: 実際に変わった行数。
    すでに同じ状態の行（同じタグがある・無い、同じ contents）は黙って飛ばす。見つからない logid は通知する"""
    if target["name"] != "logs" or not isinstance(bulk, dict):
        return 0
    if bulk.get("op") == "groups":
        return apply_bulk_groups(target, main_data, bulk)
    op, ids = bulk.get("op"), bulk.get("ids")
    if not isinstance(ids, list) or not ids or len(ids) > 100:
        print("【スキップ】bulk: 対象が不正です（1〜100件）")
        return 0
    by_id = {}
    for r in main_data:
        if isinstance(r, dict) and r.get("logid"):
            by_id.setdefault(r["logid"], []).append(r)
    changed, missing, blocked = 0, [], []
    for lid in ids:
        rows = by_id.get(lid, [])
        if len(rows) != 1:
            missing.append(lid)
            continue
        row = rows[0]
        tgt = bulk.get("target") if bulk.get("target") in ("tags", "sns", "both") else "tags"
        if op in ("replace", "add", "remove"):
            did = False
            if tgt in ("tags", "both"):
                did = _bulk_tags(row, bulk) or did
            if tgt in ("sns", "both"):
                for e in (row.get("sns") if isinstance(row.get("sns"), list) else []):
                    for u in (e.get("urls") if isinstance(e, dict) and isinstance(e.get("urls"), list) else []):
                        if isinstance(u, dict):
                            did = _bulk_tags(u, bulk) or did
            if not did:
                continue
        elif op == "title":
            old, new = bulk.get("from"), bulk.get("to") or ""
            if not old or old == new:
                continue
            fl = bulk.get("fields") if isinstance(bulk.get("fields"), list) and bulk.get("fields") else ["title"]  # 対象の欄(title を外して display_pc だけ、なども可)
            keys = [k for k, f in (("title", "title"), ("display_pc", "pc"), ("display_sp", "sp")) if f in fl]
            did = False
            for k in keys:
                t = row.get(k)
                if isinstance(t, str) and old in t:
                    row[k] = t.replace(old, new)
                    did = True
            if not did:
                continue
        elif op == "url":  # url欄の一部を置換(snsの中のURLは触らない)。置換後が空になるなら変えない
            old, new = bulk.get("from"), bulk.get("to") or ""
            u = row.get("url")
            if not old or old == new or not isinstance(u, str) or old not in u or not u.replace(old, new).strip():
                continue
            row["url"] = u.replace(old, new)
        elif op == "contents":
            v = bulk.get("value")
            if not v or row.get("contents") == v:
                continue
            if v in ANNIV_BLOCKED:
                continue
            if row.get("contents") in ANNIV_BLOCKED and linked_annivs(main_data, lid):
                blocked.append(lid)
                continue
            row["contents"] = v
        else:
            return 0
        main_data[main_data.index(row)] = reorder(target, row)
        changed += 1
    if missing:
        NOTICES.append("- **logs bulk**: 見つからない logid があります（" + ", ".join("`" + m + "`" for m in missing[:10]) + (" ..." if len(missing) > 10 else "") + "）")
    if blocked:
        NOTICES.append("- **logs bulk**: ANNIVERSARY から参照されているため contents を変えなかった行があります（" + ", ".join("`" + b + "`" for b in blocked[:10]) + "）")
    return changed


# ---------- ファイル操作 ----------


INDEX_MAP_CONTENTS = ("LIVE", "ANNIVERSARYLIVE", "RELEASEEVENT", "FANMEETING")


def write_index(target, main_data):
    """検索・候補用の軽量インデックスを書き出す（index_file が設定されたものだけ）。
    必要な項目だけを残し、空の項目は省く。メインファイルと同じ並びで、空白なしのJSONにする"""
    path = target.get("index_file")
    if not path:
        return
    out = []
    rt = ref_title(main_data) if target["name"] == "logs" else None
    for e in main_data:
        row = {k: e[k] for k in target["index_fields"] if not is_blank(e.get(k))}
        if target["name"] == "logs" and e.get("contents") in INDEX_MAP_CONTENTS:
            for k in ("map", "tags", "groups"):  # helperのtourモード(areaに紐づくmap / tags候補)とsetlistの引き継ぎ(groups)のため、LIVE / RELEASEEVENT / FANMEETING だけ入れる
                if not is_blank(e.get(k)):
                    row[k] = e[k]
        if target["name"] == "logs":
            # helperのタグ候補用: タグは全行に入れる(全体のlogs.jsonを読まなくても候補が作れる)。stags = snsリンクごとのタグを並べたもの(出現数の集計用)
            if not is_blank(e.get("tags")):
                row["tags"] = e["tags"]
            if not is_blank(e.get("venue")):
                row["venue"] = e["venue"]  # helperの会場名の候補用
            stags = [t for s in (e.get("sns") or []) if isinstance(s, dict)
                     for u in (s.get("urls") or []) if isinstance(u, dict)
                     for t in (u.get("tags") or []) if isinstance(t, str) and t.strip()]
            if stags:
                row["stags"] = stags
        if target["name"] == "logs" and e.get("ref") and "title" not in row:
            t = rt(e)
            if t:
                row["title"] = t
        if target.get("index_song_titles"):
            titles = [x.get("title") for x in (e.get("songs") or []) if isinstance(x, dict) and x.get("title")]
            if titles:
                row["songs"] = titles
        out.append(row)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, separators=(",", ":"))


def cleanup_processed_dir(processed_dir):
    """processed フォルダ内のファイルを新しい順に並べ、30個を超える古いものを削除する"""
    if not os.path.exists(processed_dir):
        return
    files = glob.glob(os.path.join(processed_dir, "*.json"))
    if len(files) <= MAX_PROCESSED_FILES:
        return
    files.sort(key=lambda x: os.path.getmtime(x))
    for file_path in files[:-MAX_PROCESSED_FILES]:
        try:
            os.remove(file_path)
            print(f"古い処理済みファイルを削除しました: {file_path}")
        except Exception as e:
            print(f"ファイルの削除に失敗しました {file_path}: {e}")


def load_json_list(path, label):
    if not os.path.exists(path):
        return []
    with open(path, "r", encoding="utf-8") as f:
        try:
            data = json.load(f)
        except json.JSONDecodeError:
            print(f"警告: {label} {path} のJSON形式が不正です。空として初期化します。")
            return []
    return data if isinstance(data, list) else []


def process_target(target, issue_map):
    queue_dir = target["queue_dir"]
    processed_dir = target["processed_dir"]
    main_file = target["main_file"]

    json_files = glob.glob(os.path.join(queue_dir, "*.json"))
    if not json_files:
        return False
    json_files.sort(key=lambda p: (os.path.getmtime(p), p))  # 古い投稿から順に適用

    main_data = load_json_list(main_file, "メインファイル")
    if target["name"] == "albums":
        LOGS_CTX["data"] = load_json_list(TARGETS[0]["main_file"], "メインファイル")
        LOGS_CTX["changed"] = False

    stats = {"added": 0, "updated": 0, "deleted": 0, "notfound": 0, "conflict": 0, "invalid": 0}
    parsed_files = []

    CTX["target"] = target["name"]
    for file_path in json_files:
        CTX["file"] = file_path
        CTX["index"] = None
        try:
            with open(file_path, "r", encoding="utf-8") as f:
                new_items = json.load(f)
        except json.JSONDecodeError as e:
            reason = explain_json_error(file_path, e)
            print(f"処理を中断: {file_path} -> {reason}")
            report_add("error", reason + "。キューに残します")
            continue
        except UnicodeDecodeError as e:
            report_add("error", f"UTF-8として読めません（{e.reason}）。文字コードをUTF-8にして保存し直してください。キューに残します")
            continue
        except Exception as e:
            print(f"処理を中断: {file_path} -> {e}")
            report_add("error", f"ファイルを読み込めません（{type(e).__name__}: {e}）。キューに残します")
            continue

        if isinstance(new_items, dict):
            new_items = [new_items]
        elif not isinstance(new_items, list):
            report_add("error", f"中身がオブジェクト {{ }} または配列 [ ] ではありません（{type(new_items).__name__}）。キューに残します")
            continue

        for i, raw in enumerate(new_items):
            CTX["index"] = i
            if not isinstance(raw, dict):
                report_add("skip", f"{i + 1}件目がオブジェクト {{ }} ではありません（{type(raw).__name__}）")
                stats["invalid"] += 1
                continue
            try:
                if "_bulk" in raw:
                    stats["updated"] += apply_bulk(target, main_data, raw["_bulk"])
                    continue
                stats[apply_item(target, main_data, raw, issue_map)] += 1
            except Exception as e:  # 1件の想定外エラーで全体を止めない
                import traceback
                tb = traceback.extract_tb(e.__traceback__)[-1]
                report_add("error", f"想定外のエラー: {type(e).__name__}: {e}（merge_json.py {tb.lineno}行目 {tb.name}）")
                stats["invalid"] += 1
        CTX["index"] = None
        parsed_files.append(file_path)

    changed = stats["added"] + stats["updated"] + stats["deleted"]

    if changed and target["name"] == "logs" and SNS_TOUCHED:
        n_add, n_new = propagate_sns_rows(main_data, set(SNS_TOUCHED), set(SNS_FORCE))
        if n_add:
            NOTICES.append(f"- **SNS行**: 登録・更新した行のSNSリンク {n_add} 件を、同じ日のグループ別のSNS行にも入れました（新しく作った行 {n_new}）")
    SNS_TOUCHED.clear()
    SNS_FORCE.clear()
    _FORCE_CUR[0] = False
    if changed:
        if target["sort_key"]:
            main_data.sort(key=target["sort_key"], reverse=target["sort_reverse"])
        os.makedirs(os.path.dirname(main_file), exist_ok=True)
        with open(main_file, "w", encoding="utf-8") as f:
            json.dump(main_data, f, ensure_ascii=False, indent=2)
        write_index(target, main_data)
    if target["name"] == "albums" and LOGS_CTX["changed"]:
        logs_target = TARGETS[0]
        with open(logs_target["main_file"], "w", encoding="utf-8") as f:
            json.dump(LOGS_CTX["data"], f, ensure_ascii=False, indent=2)
        write_index(logs_target, LOGS_CTX["data"])
        changed = changed or 1

    # 読み込めたファイルは、スキップ分も含めて processed へ移動する（同じ警告を毎回出さないため）
    if parsed_files:
        os.makedirs(processed_dir, exist_ok=True)
        for file_path in parsed_files:
            dest_path = os.path.join(processed_dir, os.path.basename(file_path))
            if os.path.exists(dest_path):
                os.remove(dest_path)
            shutil.move(file_path, dest_path)
        cleanup_processed_dir(processed_dir)

    print(f"[{target['name']}] 追加{stats['added']}件 / 更新{stats['updated']}件 / "
          f"削除{stats['deleted']}件 / 削除対象なし{stats['notfound']}件 / "
          f"競合スキップ{stats['conflict']}件 / 不正スキップ{stats['invalid']}件")
    return changed > 0


def venue_state():
    """logs の venue 連携用: 処理前後を比べるための、logid → (venue, setlistid) と、setlist の setlistid 一覧"""
    logs = {}
    for r in load_json_list(TARGETS[0]["main_file"], "メインファイル"):
        if isinstance(r, dict) and r.get("logid"):
            logs[r["logid"]] = (str(r.get("venue") or "").strip(), str(r.get("setlistid") or ""))
    sids = {r.get("setlistid") for r in load_json_list(TARGETS[1]["main_file"], "メインファイル") if isinstance(r, dict)}
    return logs, sids


def sync_venue(before):
    """logs の venue を、結びついた setlist(setlistid が同じ)の venue にそろえる。
    ・logs の venue を登録・変更したら、setlist の venue を常に上書きする / 空にしたら setlist の venue も消す
    ・setlist を新規登録したときは、結びついた logs の venue を初期値にする(setlist 側で venue を入力していない場合)"""
    logs_before, sids_before = before
    logs_t, set_t = TARGETS[0], TARGETS[1]
    logs = load_json_list(logs_t["main_file"], "メインファイル")
    setlist = load_json_list(set_t["main_file"], "メインファイル")
    if not logs or not setlist:
        return False
    ev = {}  # setlistid -> 新しい venue(消すときは None)
    by_sid = {}  # setlistid -> logs の venue(新しい順に最初のもの)
    for r in logs:  # logs は新しい日付順
        if not isinstance(r, dict) or r.get("ref"):
            continue
        sid, v = str(r.get("setlistid") or ""), str(r.get("venue") or "").strip()
        if sid and v and sid not in by_sid:
            by_sid[sid] = v
        was = logs_before.get(r.get("logid"), ("", ""))
        if not sid or (v, sid) == was:
            continue
        if v:
            ev.setdefault(sid, v)
        elif was[0]:
            ev.setdefault(sid, None)  # venue を空にした
    for r in setlist:
        sid = r.get("setlistid") if isinstance(r, dict) else None
        if sid and sid not in sids_before and sid not in ev and by_sid.get(sid) and is_blank(r.get("venue")):
            ev[sid] = by_sid[sid]  # setlist の新規登録: logs の venue を初期値に
    changed = False
    for i, r in enumerate(setlist):
        sid = r.get("setlistid") if isinstance(r, dict) else None
        if sid not in ev:
            continue
        v, one = ev[sid], False
        if v is None:
            if "venue" in r:
                del r["venue"]; one = True
        elif r.get("venue") != v:
            r["venue"] = v; one = True
        if one:
            setlist[i] = reorder(set_t, r)
            changed = True
    if changed:
        with open(set_t["main_file"], "w", encoding="utf-8") as f:
            json.dump(setlist, f, ensure_ascii=False, indent=2)
        write_index(set_t, setlist)
        print(f"[venue] logs の venue を setlist {len(ev)}件に反映しました")
    return changed


MANIFEST_FILE = "data/manifest.json"


def write_manifest():
    """viewer用のバージョン表。メインのデータファイルごとに、中身のハッシュ(sha256の先頭16文字)とバイト数を書く。
    viewerはこの小さなファイル1つを見るだけで、どのファイルが変わったか分かる(GitHub APIを使わない)。
    updated は、中身が変わった時刻(日本時間)。viewer の「updated >」に使う。
    中身が同じなら前の値を引き継ぐので、内容は変わらず、空のコミットは増えない"""
    old_text = None
    if os.path.exists(MANIFEST_FILE):
        with open(MANIFEST_FILE, "r", encoding="utf-8") as f:
            old_text = f.read()
    try:
        old_files = json.loads(old_text or "{}").get("files") or {}
    except (json.JSONDecodeError, AttributeError):
        old_files = {}
    now = datetime.now(timezone(timedelta(hours=9))).isoformat(timespec="seconds")
    files = {}
    for target in TARGETS:
        path = target["main_file"]
        if not os.path.exists(path):
            continue
        with open(path, "rb") as f:
            raw = f.read()
        entry = {"hash": hashlib.sha256(raw).hexdigest()[:16], "size": len(raw)}
        old = old_files.get(path) or {}
        if old.get("hash") != entry["hash"]:
            entry["updated"] = now
        elif old.get("updated"):
            entry["updated"] = old["updated"]
        files[path] = entry
    os.makedirs(os.path.dirname(MANIFEST_FILE), exist_ok=True)
    new_text = json.dumps({"files": files}, ensure_ascii=False, sort_keys=True, indent=1) + "\n"
    if new_text != old_text:
        with open(MANIFEST_FILE, "w", encoding="utf-8", newline="\n") as f:
            f.write(new_text)
        print(f"マニフェストを更新しました: {MANIFEST_FILE}")


def rebuild_indexes():
    """メインファイルから軽量インデックスだけを作り直す（初回の作成用: python merge_json.py --rebuild-index）"""
    for target in TARGETS:
        if target.get("index_file"):
            data = load_json_list(target["main_file"], "メインファイル")
            write_index(target, data)
            print(f"[{target['name']}] インデックスを作成しました: {target['index_file']} ({len(data)}件)")
    write_manifest()


def main():
    if "--rebuild-index" in sys.argv:
        rebuild_indexes()
        return
    if "--rebuild-manifest" in sys.argv:  # データを手で直接編集したときなど: マニフェストだけ作り直す
        write_manifest()
        return
    sys.stdout = _Tee(sys.stdout)
    issue_map_raw = {}
    if os.path.exists(ISSUE_MAP_FILE):
        try:
            with open(ISSUE_MAP_FILE, "r", encoding="utf-8") as f:
                issue_map_raw = json.load(f)
        except json.JSONDecodeError:
            print(f"警告: {ISSUE_MAP_FILE} が不正なため空として扱います。")
    issue_map = dict(issue_map_raw) if isinstance(issue_map_raw, dict) else {}

    updated = False
    venue_before = venue_state()
    for target in TARGETS:
        if process_target(target, issue_map):
            updated = True
    try:
        if sync_venue(venue_before):
            updated = True
    except Exception as e:  # venue の連携で失敗しても、ほかの処理結果は残す
        report_add("error", f"logs の venue を setlist へ反映できませんでした: {type(e).__name__}: {e}")

    if issue_map != issue_map_raw:
        os.makedirs(os.path.dirname(ISSUE_MAP_FILE), exist_ok=True)
        with open(ISSUE_MAP_FILE, "w", encoding="utf-8") as f:
            json.dump(issue_map, f, ensure_ascii=False, indent=2)

    if NOTICES:
        with open(NOTICE_FILE, "w", encoding="utf-8") as f:
            f.write("⚠️ 一部の処理を実行できませんでした。\n\n" + "\n".join(NOTICES)
                    + "\n\nIDを確認して、Issueを編集すると再処理されます。\n")

    if not updated:
        print("新規に追加・更新された有効なデータはありませんでした。")
    write_manifest()  # 毎回(変更がなくても)。内容が同じなら何も書かない
    write_report()
    # 読み込めなかったファイルがあるときは終了コード1（Actionsで失敗表示にして気づけるように。データの保存は先に済んでいる）
    if any(r["level"] == "error" for r in REPORT):
        sys.exit(1)


if __name__ == "__main__":
    main()
