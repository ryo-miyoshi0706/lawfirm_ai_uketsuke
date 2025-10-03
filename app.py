import os
import re
import json
from dotenv import load_dotenv
from flask import Flask, request, abort
from linebot import LineBotApi, WebhookHandler
from linebot.exceptions import InvalidSignatureError
from linebot.models import MessageEvent, TextMessage, TextSendMessage
import requests

load_dotenv()

app = Flask(__name__)

CHANNEL_SECRET = os.getenv("LINE_CHANNEL_SECRET")
CHANNEL_ACCESS_TOKEN = os.getenv("LINE_CHANNEL_ACCESS_TOKEN")
SLACK_WEBHOOK_URL = os.getenv("SLACK_WEBHOOK_URL")

if CHANNEL_SECRET is None or CHANNEL_ACCESS_TOKEN is None:
    raise RuntimeError("LINE credentials are not set.")

line_bot_api = LineBotApi(CHANNEL_ACCESS_TOKEN)
handler = WebhookHandler(CHANNEL_SECRET)

# ---- Healthcheck ----
@app.route("/", methods=["GET"])
def root():
    return "OK", 200

@app.route("/healthz", methods=["GET"])
def healthz():
    return "healthy", 200

# ---- 簡易ステート ----
SESSIONS = {}

# ---- 業者判定 ----
SOFT_YAMIKIN = {"マネーギフト", "すぐカリ"}
YAMIKIN = {"田中", "即日融資"}

def classify_vendor(vendor_name: str) -> str:
    if not vendor_name:
        return ""
    v = vendor_name.strip()
    if v in SOFT_YAMIKIN:
        return "ソフト闇金"
    if v in YAMIKIN:
        return "闇金"
    return ""

# ---- フォーマット・バリデーション ----
PHONE_RE = re.compile(r"(?:\+?81[\-\s]?)?0\d{1,4}[\-\s]?\d{1,4}[\-\s]?\d{3,4}")

def looks_like_phone(s: str) -> bool:
    return bool(PHONE_RE.search(s))

def extract_phone(s: str) -> str:
    m = PHONE_RE.search(s)
    return m.group(0) if m else ""

# ---- 定型メッセージ ----
ASK_CORE = (
    "はじめに、下記3点を【指定フォーマット】でお知らせください。\n"
    "1) お名前（フルネーム）\n"
    "2) ご利用中の業者名\n"
    "3) お電話番号\n\n"
    "返信は次の形式でお願いします：\n"
    "名前: 山田太郎\n"
    "業者: すぐカリ\n"
    "電話: 090-1234-5678\n\n"
    "※まずは上記3点のご共有をお願いします。"
)

ASK_NAME = "ありがとうございます。まずはお名前（フルネーム）を次の形式でご返信ください。\n例）名前: 山田太郎"
ASK_VENDOR = "ありがとうございます。次に、ご利用中の業者名を次の形式でご返信ください。\n例）業者: すぐカリ"
ASK_PHONE = "ありがとうございます。最後に、ご連絡先のお電話番号を次の形式でご返信ください。\n例）電話: 090-1234-5678"

def ask_extra(category_hint: str) -> str:
    cat_line = f"（判定：{category_hint}の可能性）\n" if category_hint else ""
    return (
        f"{cat_line}"
        "追加で以下を【指定フォーマット】で教えてください。\n\n"
        "A) 対面取引の有無\n"
        "例）対面: あり   または   対面: なし\n\n"
        "B) 業者の連絡先（電話番号が無い場合は、各種ID）\n"
        "例）業者連絡先: 03-1234-5678   または   業者連絡先: LINE:xxxxx\n\n"
        "C) これまでに受け取っている合計金額（概算でOK）\n"
        "例）受取合計: 120000\n\n"
        "D) これまでに払っている合計金額（概算でOK）\n"
        "例）支払合計: 80000"
    )

CONFIRM_FIXED = "上記内容で間違いございませんでしょうか。\n修正や補足があればお知らせください。"

FINAL_MSG = (
    "大変お待たせ致しました。\n\n"
    "業社とのやりとりにて、非常に心労も多かったことお見舞い申し上げます。\n\n"
    "何点かご質問と、今後の流れについてお電話にて説明させて頂ければと思いますので、ご都合の良い時間をご返信下さい。\n\n"
    "(TEL：0120-137-299の番号から発信いたします。)"
)

REASSURE = "ご連絡ありがとうございます。ご不安な状況かと存じますが、当事務所で対応可能です。"

# ---- 通話希望時間の簡易抽出 ----
def parse_call_time(text: str) -> str:
    norm = text.strip()
    norm = re.sub(r"\b(p\.?m\.?)\b", "pm", norm, flags=re.IGNORECASE)
    norm = re.sub(r"\b(a\.?m\.?)\b", "am", norm, flags=re.IGNORECASE)

    # 15:30 / 9:05
    m = re.search(r"\b(\d{1,2}):(\d{2})\b", norm)
    if m:
        hh = int(m.group(1))
        mm = int(m.group(2))
        if 0 <= hh <= 23 and 0 <= mm <= 59:
            return f"{hh:02d}:{mm:02d}"

    # 午前/午後 指定
    m = re.search(r"(午前|午後)\s*(\d{1,2})\s*時\s*(?:(\d{1,2})\s*分)?", norm)
    if m:
        ampm = m.group(1)
        hh = int(m.group(2))
        mm = 0
        if m.group(3):
            mm = int(m.group(3))
        elif "半" in norm[m.start():m.end()+3]:
            mm = 30
        if ampm == "午後" and hh < 12:
            hh += 12
        if ampm == "午前" and hh == 12:
            hh = 0
        if 0 <= hh <= 23 and 0 <= mm <= 59:
            return f"{hh:02d}:{mm:02d}"

    # 15時30分 / 15時半 / 15時
    m = re.search(r"(\d{1,2})\s*時\s*(?:(\d{1,2})\s*分)?", norm)
    if m:
        hh = int(m.group(1))
        mm = 0
        if m.group(2):
            mm = int(m.group(2))
        elif "半" in norm:
            mm = 30
        if 0 <= hh <= 23 and 0 <= mm <= 59:
            return f"{hh:02d}:{mm:02d}"

    # 18-19時
    m = re.search(r"(\d{1,2})\s*[\-〜~]\s*(\d{1,2})\s*時", norm)
    if m:
        hh = int(m.group(1))
        if 0 <= hh <= 23:
            return f"{hh:02d}:00"

    # 3pm / 11 am
    m = re.search(r"\b(\d{1,2})\s*(am|pm)\b", norm, flags=re.IGNORECASE)
    if m:
        hh = int(m.group(1))
        marker = m.group(2).lower()
        if marker == "pm" and hh < 12:
            hh += 12
        if marker == "am" and hh == 12:
            hh = 0
        if 0 <= hh <= 23:
            return f"{hh:02d}:00"

    return ""

# ---- 受信テキストの簡易意図判定 ----
def seems_like_question(text: str) -> bool:
    return any(k in text for k in ["？", "?", "どうすれば", "大丈夫", "違法", "怖い", "督促", "取り立て"])

# ---- 逆質問へのサイト準拠回答 ----
def answer_site_faq(text: str) -> str:
    t = text.lower()
    url = "https://yamalawyer.or.jp/"
    if any(k in t for k in ["闇金", "やみきん", "ソフト闇金", "違法業者"]):
        return f"闇金対応：違法な貸金業者に対し、交渉や法的対策で被害回避と解決を支援します。早期のご相談が有効です。詳細は公式サイトをご確認ください：{url}"
    if any(k in t for k in ["債務整理", "任意整理", "個人再生", "自己破産"]):
        return f"債務整理：返済負担の軽減を図る手続の総称です。状況に応じて任意整理・個人再生・自己破産等を提案します。詳しくは公式サイトをご確認ください：{url}"
    if any(k in t for k in ["時効", "援用"]):
        return f"時効援用：一定期間以上の未返済債権について、返済義務が消滅したことを主張する手続です。要件が個別に異なるため早めの確認が推奨です。公式：{url}"
    if any(k in t for k in ["返金", "返還", "詐欺", "占い"]):
        return f"返金請求：不当な請求や詐欺的商法等に対し、返金回収を目指します。ケースにより方針が異なります。公式：{url}"
    if any(k in t for k in ["費用", "料金", "相談料", "値段"]):
        return f"費用：案件の内容・方針により異なります。明瞭で利用しやすい費用設定を心がけています。詳細は公式サイトの費用ページをご覧ください：{url}"
    if any(k in t for k in ["電話", "連絡", "受付", "時間", "営業時間"]):
        return f"受付：お電話は平日9:00〜18:00を基本に承っています。混雑状況により前後する場合があります。公式：{url}"
    return f"ご質問ありがとうございます。詳細は公式サイトをご参照ください：{url}"

def build_next_prompt(state: dict) -> str:
    data = state.get("data", {})
    if not data.get("name"):
        return ASK_NAME
    if not data.get("vendor"):
        return ASK_VENDOR
    if not data.get("phone"):
        return ASK_PHONE
    return ask_extra(data.get("category", ""))

# ---- Slack通知 ----
def notify_slack(payload: dict):
    if not SLACK_WEBHOOK_URL:
        return
    try:
        requests.post(SLACK_WEBHOOK_URL, data=json.dumps(payload), headers={"Content-Type":"application/json"}, timeout=3)
    except Exception:
        pass

# ---- サマリー作成 ----
def build_summary(data: dict) -> str:
    def _sanitize_amount(value: str) -> str:
        if not isinstance(value, str):
            value = str(value or "")
        m = re.search(r"([0-9,]+)", value)
        return (m.group(1).replace(",", "") if m else value) or "不明"

    amount_received_val = _sanitize_amount(data.get("amount_received", "")) if data.get("amount_received") else "不明"
    amount_paid_val = _sanitize_amount(data.get("amount_paid", "")) if data.get("amount_paid") else "不明"

    lines = [
        "【ご相談内容まとめ】",
        f"- お名前：{data.get('name','')}",
        f"- ご利用業者：{data.get('vendor','')}（{data.get('category','不明')}）" if data.get('vendor') else "- ご利用業者：",
        f"- ご連絡先：{data.get('phone','')}",
        f"- 対面取引：{data.get('in_person','')}",
        f"- 業者連絡先：{data.get('vendor_contact','')}",
        f"- 受取合計：{('約' if data.get('amount_received') else '')}{amount_received_val}",
        f"- 支払合計：{('約' if data.get('amount_paid') else '')}{amount_paid_val}",
        "",
        CONFIRM_FIXED
    ]
    return "\n".join(lines)

# ---- 入力の段階的パース ----
def fill_core_fields(user_state: dict, incoming_text: str):
    data = user_state.setdefault("data", {})

    # 電話
    if not data.get("phone"):
        ph = extract_phone(incoming_text)
        if ph:
            data["phone"] = ph

    # 名前
    if not data.get("name"):
        m = re.search(r"(?:名前|氏名)[:：]\s*([^\n]+)", incoming_text)
        if m:
            data["name"] = m.group(1).strip()
        else:
            if re.search(r"[\u3040-\u30FF\u4E00-\u9FFF]", incoming_text) and " " in incoming_text:
                cand = incoming_text.split()
                if len(cand) >= 2:
                    data["name"] = (cand[0] + cand[1]).strip()

    # 業者
    if not data.get("vendor"):
        m = re.search(r"(?:業者(?:名)?|会社)\s*(?:[:：=は]\s*)?([^\n]+)", incoming_text)
        if m:
            vendor_text = m.group(1).strip()
            vendor_text = re.split(r"[。!！?？\n]", vendor_text)[0].strip()
            data["vendor"] = vendor_text
        else:
            mentions_vendor_context = any(k in incoming_text for k in ["業者", "会社", "店", "業社"])
            if mentions_vendor_context:
                for v in list(SOFT_YAMIKIN | YAMIKIN):
                    if v in incoming_text:
                        data["vendor"] = v
                        break

    # カテゴリ
    if data.get("vendor") and not data.get("category"):
        data["category"] = classify_vendor(data["vendor"])

# ---- CONFIRM応答の簡易判定 ----
OK_TOKENS = ["問題なし", "大丈夫", "間違いありません", "OK", "ＯＫ", "ok", "はい", "そのままで", "お願いします", "大丈夫です"]
FIX_TOKENS = ["修正", "訂正", "変更", "違う", "間違い", "直し", "追記", "補足"]

def is_ok_reply(text: str) -> bool:
    return any(tok.lower() in text.lower() for tok in OK_TOKENS)

def seems_fix_intent(text: str) -> bool:
    return any(tok in text for tok in FIX_TOKENS)

# ---- フィールド別簡易修正適用 ----
def try_apply_corrections(data: dict, text: str) -> bool:
    applied = False

    # 対面取引
    if "対面" in text:
        if "あり" in text or "有" in text:
            data["in_person"] = "あり"; applied = True
        elif "なし" in text or "無" in text:
            data["in_person"] = "なし"; applied = True

    # 受取合計
    if any(k in text for k in ["受取", "受け取り", "入金"]):
        m = re.search(r"(?:受取|受け取り|入金)[^\d]*([0-9,]+)", text)
        if m:
            data["amount_received"] = m.group(1).replace(",", "")
            applied = True

    # 支払合計
    if any(k in text for k in ["支払", "返済", "出金"]):
        m = re.search(r"(?:支払|返済|出金)[^\d]*([0-9,]+)", text)
        if m:
            data["amount_paid"] = m.group(1).replace(",", "")
            applied = True

    # 業者連絡先
    if any(k in text for k in ["業者", "連絡", "LINE", "Twitter", "Signal", "シグナル", "ツイッター", "ID"]):
        ph = extract_phone(text)
        if ph:
            data["vendor_contact"] = ph; applied = True
        else:
            if not re.search(r"(?:受取|受け取り|入金|支払|返済|出金).*?[0-9,]", text):
                m = re.search(r"(LINE|Twitter|X|Signal|シグナル|ツイッター|ID)[:：]?\s*([^\s\n]+)", text, re.IGNORECASE)
            else:
                m = None
            if m:
                data["vendor_contact"] = f"{m.group(1)}:{m.group(2)}"; applied = True

    # 依頼者電話番号
    if "電話" in text and looks_like_phone(text):
        data["phone"] = extract_phone(text); applied = True

    # 業者名
    if "業者" in text and ("：" in text or ":" in text):
        m = re.search(r"(?:業者(?:名)?|会社)[:：]\s*([^\n]+)", text)
        if m:
            vendor = m.group(1).strip()
            data["vendor"] = vendor
            data["category"] = classify_vendor(vendor) or data.get("category", "")
            applied = True

    return applied

# ---- Webhook ----
@app.route("/callback", methods=["POST"])
def callback():
    signature = request.headers.get("X-Line-Signature", "")
    body = request.get_data(as_text=True)
    try:
        handler.handle(body, signature)
    except InvalidSignatureError:
        abort(400)
    return "OK"

@handler.add(MessageEvent, message=TextMessage)
def handle_message(event: MessageEvent):
    user_id = event.source.user_id
    text = event.message.text.strip()

    state = SESSIONS.get(user_id, {"stage": "INIT", "data": {}})

    # INIT：初回は必ずフォーマット案内を返す
    if state["stage"] == "INIT":
        state["stage"] = "NEEDS_CORE"
        SESSIONS[user_id] = state
        msg = f"{REASSURE}\n\n{ASK_CORE}" if seems_like_question(text) else ASK_CORE
        line_bot_api.reply_message(event.reply_token, TextSendMessage(text=msg))
        return

    # NEEDS_CORE：3点を順に埋める
    if state["stage"] == "NEEDS_CORE":
        fill_core_fields(state, text)
        data = state["data"]
        if not data.get("name"):
            line_bot_api.reply_message(event.reply_token, TextSendMessage(text=ASK_NAME)); return
        if not data.get("vendor"):
            line_bot_api.reply_message(event.reply_token, TextSendMessage(text=ASK_VENDOR)); return
        if not data.get("phone"):
            if looks_like_phone(text):
                data["phone"] = extract_phone(text)
            else:
                if seems_like_question(text):
                    ans = answer_site_faq(text)
                    prompt = build_next_prompt(state)
                    line_bot_api.reply_message(event.reply_token, TextSendMessage(text=f"{ans}\n\n{prompt}")); return
                line_bot_api.reply_message(event.reply_token, TextSendMessage(text=ASK_PHONE)); return
        data["category"] = data.get("category") or classify_vendor(data["vendor"])
        state["stage"] = "NEEDS_EXTRA"
        SESSIONS[user_id] = state
        line_bot_api.reply_message(event.reply_token, TextSendMessage(text=ask_extra(data.get("category",""))))
        return

    # NEEDS_EXTRA：A〜D収集
    if state["stage"] == "NEEDS_EXTRA":
        data = state["data"]
        if seems_like_question(text):
            ans = answer_site_faq(text)
            missing = []
            if "in_person" not in data: missing.append("A) 対面: あり/なし")
            if "vendor_contact" not in data: missing.append("B) 業者連絡先: 03-xxxx-xxxx または LINE:xxxx")
            if "amount_received" not in data: missing.append("C) 受取合計: 数字のみ(例 120000)")
            if "amount_paid" not in data: missing.append("D) 支払合計: 数字のみ(例 80000)")
            tail = ("ありがとうございます。続けて、以下を教えてください。\n" + "\n".join(missing)) if missing else CONFIRM_FIXED
            line_bot_api.reply_message(event.reply_token, TextSendMessage(text=f"{ans}\n\n{tail}"))
            return
        # A) 対面
        if "in_person" not in data:
            if "あり" in text or "有" in text:
                data["in_person"] = "あり"
            elif "なし" in text or "無" in text:
                data["in_person"] = "なし"
        # B) 連絡先
        if "vendor_contact" not in data:
            ph = extract_phone(text)
            if ph:
                data["vendor_contact"] = ph
            else:
                m = re.search(r"(LINE|Twitter|X|Signal|シグナル|ツイッター|ID)[:：]?\s*([^\s\n]+)", text, re.IGNORECASE)
                if m:
                    data["vendor_contact"] = f"{m.group(1)}:{m.group(2)}"
        # C) 受取
        if "amount_received" not in data:
            m = re.search(r"(受取|受け取り|入金)[^\d]*([0-9,]+)", text)
            if m: data["amount_received"] = m.group(2).replace(",", "")
        # D) 支払
        if "amount_paid" not in data:
            m = re.search(r"(支払|返済|出金)[^\d]*([0-9,]+)", text)
            if m: data["amount_paid"] = m.group(2).replace(",", "")

        # 足りているか
        missing = []
        if "in_person" not in data: missing.append("A) 対面取引の有無（あり/なし）")
        if "vendor_contact" not in data: missing.append("B) 業者の連絡先（電話番号 or LINE/Twitter/Signal等のID）")
        if "amount_received" not in data: missing.append("C) これまでに受け取っている合計金額（概算でOK）")
        if "amount_paid" not in data: missing.append("D) これまでに払っている合計金額（概算でOK）")

        if missing:
            msg = "ありがとうございます。続けて、以下を教えてください。\n" + "\n".join(missing)
            line_bot_api.reply_message(event.reply_token, TextSendMessage(text=msg))
            return

        # すべて揃った → サマリー＋固定文 → 確認待ち
        summary = build_summary(data)
        state["stage"] = "CONFIRM"
        SESSIONS[user_id] = state
        line_bot_api.reply_message(event.reply_token, TextSendMessage(text=summary))
        return

    # CONFIRM：OKで最終案内、修正なら反映→再サマリー
    if state["stage"] == "CONFIRM":
        data = state["data"]
        if seems_like_question(text) and not is_ok_reply(text) and not seems_fix_intent(text):
            ans = answer_site_faq(text)
            summary = build_summary(data)
            line_bot_api.reply_message(event.reply_token, TextSendMessage(text=f"{ans}\n\n{summary}"))
            return
        if is_ok_reply(text):
            notify_slack({
                "text": "【闇金/ソフト闇金 一次受付 確認済み】",
                "attachments": [{
                    "color": "#36a64f",
                    "fields": [
                        {"title": "氏名", "value": data.get("name",""), "short": True},
                        {"title": "電話", "value": data.get("phone",""), "short": True},
                        {"title": "業者名", "value": data.get("vendor",""), "short": True},
                        {"title": "カテゴリ推定", "value": data.get("category","不明"), "short": True},
                        {"title": "対面取引", "value": data.get("in_person",""), "short": True},
                        {"title": "業者連絡先", "value": data.get("vendor_contact",""), "short": True},
                        {"title": "受取合計", "value": data.get("amount_received",""), "short": True},
                        {"title": "支払合計", "value": data.get("amount_paid",""), "short": True},
                    ]
                }]
            })
            state["stage"] = "DONE"
            SESSIONS[user_id] = state
            line_bot_api.reply_message(event.reply_token, TextSendMessage(text=FINAL_MSG))
            return

        if seems_fix_intent(text):
            changed = try_apply_corrections(data, text)
            if not changed:
                line_bot_api.reply_message(
                    event.reply_token,
                    TextSendMessage(text="ありがとうございます。どの項目をどのように修正いたしますか？（例：受取合計を12万円に修正、業者連絡先をLINE:xxxxxに変更 等）")
                )
                return
            summary = build_summary(data)
            line_bot_api.reply_message(event.reply_token, TextSendMessage(text=summary))
            return

        line_bot_api.reply_message(
            event.reply_token,
            TextSendMessage(text="恐れ入ります。上記内容で問題なければ「問題なし」または「OK」等とご返信ください。修正があれば具体的にお知らせください。")
        )
        return

    # DONE 以降：電話時間の調整へ
    if state["stage"] == "DONE":
        data = state.get("data", {})
        if data.get("call_time"):
            return

        candidate = parse_call_time(text)
        if candidate:
            data["call_time"] = candidate
            state["data"] = data
            SESSIONS[user_id] = state
            line_bot_api.reply_message(
                event.reply_token,
                TextSendMessage(text=f"ありがとうございます。{candidate} にお電話いたします。変更があればご連絡ください。")
            )
            return

        line_bot_api.reply_message(
            event.reply_token,
            TextSendMessage(text=(
                "ご返信ありがとうございます。折り返しのお電話のご都合の良い時間をお知らせください。\n"
                "例）15:30 / 15時半 / 18-19時"
            ))
        )
        return

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8000)
