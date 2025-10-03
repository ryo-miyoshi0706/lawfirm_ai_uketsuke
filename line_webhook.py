# line_webhook.py
from __future__ import annotations
import os
from fastapi import APIRouter, Request, HTTPException
from fastapi.responses import PlainTextResponse
from linebot import LineBotApi, WebhookParser
from linebot.models import MessageEvent, TextMessage
from linebot.exceptions import InvalidSignatureError

from app import (
    get_session, set_session, nlu_extract_fields, nlu_confirm,
    classify_vendor, build_summary, log_turn
)

router = APIRouter()

CHANNEL_SECRET = os.getenv("LINE_CHANNEL_SECRET")
CHANNEL_ACCESS_TOKEN = os.getenv("LINE_CHANNEL_ACCESS_TOKEN")

if not CHANNEL_SECRET or not CHANNEL_ACCESS_TOKEN:
    raise RuntimeError("LINE_CHANNEL_SECRET/LINE_CHANNEL_ACCESS_TOKEN are not set.")

line_bot_api = LineBotApi(CHANNEL_ACCESS_TOKEN)
parser = WebhookParser(CHANNEL_SECRET)

REASSURE = "ご連絡ありがとうございます。ご不安な状況かと存じますが、当事務所で対応可能です。"
ASK_CORE = (
    "はじめに、下記3点をお知らせください。\n"
    "1) お名前（フルネーム）\n"
    "2) ご利用中の業者名\n"
    "3) お電話番号\n"
    "※先にご不安・ご質問があれば一言で構いません。確認後、上記3点のご共有をお願いします。"
)
ASK_NAME = "ありがとうございます。差し支えなければ、まずはお名前（フルネーム）を教えてください。"
ASK_VENDOR = "ありがとうございます。次に、ご利用中の業者名を教えてください。"
ASK_PHONE = "ありがとうございます。最後に、ご連絡先のお電話番号を教えてください。"

def ask_extra(category_hint: str) -> str:
    cat_line = f"（判定：{category_hint}の可能性）\n" if category_hint else ""
    return (
        f"{cat_line}"
        "追加で以下を教えてください。\n"
        "A) 対面取引の有無（あり/なし）\n"
        "B) 業者の連絡先（電話番号が無い場合は、LINE/Twitter/Signal等のID）\n"
        "C) これまでに受け取っている合計金額（概算でOK）\n"
        "D) これまでに払っている合計金額（概算でOK）"
    )

FINAL_MSG = (
    "大変お待たせ致しました。\n\n"
    "業社とのやりとりにて、非常に心労も多かったことお見舞い申し上げます。\n\n"
    "何点かご質問と、今後の流れについてお電話にて説明させて頂ければと思いますので、ご都合の良い時間をご返信下さい。\n\n"
    "(TEL：0120-137-299の番号から発信いたします。)"
)

def reply(reply_token: str, text: str):
    line_bot_api.reply_message(reply_token, TextMessage(text=text))

@router.post("/webhook", response_class=PlainTextResponse)
async def webhook(request: Request):
    signature = request.headers.get("X-Line-Signature", "")
    body = await request.body()
    body_text = body.decode("utf-8")

    try:
        events = parser.parse(body_text, signature)
    except InvalidSignatureError:
        raise HTTPException(status_code=400, detail="Invalid signature")

    for event in events:
        if not isinstance(event, MessageEvent) or not isinstance(event.message, TextMessage):
            continue

        user_id = event.source.user_id
        text = (event.message.text or "").strip()
        state = get_session(user_id)

        # INIT → NEEDS_CORE
        if state["stage"] == "INIT":
            state["stage"] = "NEEDS_CORE"
            set_session(user_id, state)
            # 先にLLMで抽出（自由文対策）
            extracted = nlu_extract_fields(text)
            data = state.setdefault("data", {})
            if extracted.name and not data.get("name"): data["name"] = extracted.name
            if extracted.vendor and not data.get("vendor"): data["vendor"] = extracted.vendor
            if extracted.phone and not data.get("phone"): data["phone"] = extracted.phone

            # 足りない項目を順に促す
            if not data.get("name"):
                reply(event.reply_token, f"{REASSURE}\n\n{ASK_NAME}")
                log_turn(user_id, "INIT->ASK_NAME", text, f"{REASSURE}\n\n{ASK_NAME}")
                continue
            if not data.get("vendor"):
                reply(event.reply_token, ASK_VENDOR)
                log_turn(user_id, "ASK_VENDOR", text, ASK_VENDOR)
                continue
            if not data.get("phone"):
                reply(event.reply_token, ASK_PHONE)
                log_turn(user_id, "ASK_PHONE", text, ASK_PHONE)
                continue

            # 3点そろい → カテゴリ＆追加質問へ
            data["category"] = data.get("category") or classify_vendor(data.get("vendor", ""))
            state["stage"] = "NEEDS_EXTRA"
            set_session(user_id, state)
            msg = ask_extra(data.get("category", ""))
            reply(event.reply_token, msg)
            log_turn(user_id, "ASK_EXTRA", text, msg)
            continue

        # NEEDS_CORE：逐次補完
        if state["stage"] == "NEEDS_CORE":
            data = state.setdefault("data", {})
            extracted = nlu_extract_fields(text)

            if not data.get("name") and extracted.name:
                data["name"] = extracted.name
            if not data.get("vendor") and extracted.vendor:
                data["vendor"] = extracted.vendor
            if not data.get("phone") and extracted.phone:
                data["phone"] = extracted.phone

            # 足りない項目を促す
            if not data.get("name"):
                reply(event.reply_token, ASK_NAME); log_turn(user_id, "ASK_NAME", text, ASK_NAME); continue
            if not data.get("vendor"):
                reply(event.reply_token, ASK_VENDOR); log_turn(user_id, "ASK_VENDOR", text, ASK_VENDOR); continue
            if not data.get("phone"):
                reply(event.reply_token, ASK_PHONE); log_turn(user_id, "ASK_PHONE", text, ASK_PHONE); continue

            data["category"] = data.get("category") or classify_vendor(data.get("vendor", ""))
            state["stage"] = "NEEDS_EXTRA"
            set_session(user_id, state)
            msg = ask_extra(data.get("category", ""))
            reply(event.reply_token, msg)
            log_turn(user_id, "ASK_EXTRA", text, msg)
            continue

        # NEEDS_EXTRA：A〜D収集
        if state["stage"] == "NEEDS_EXTRA":
            data = state.setdefault("data", {})
            # LLM抽出（自由文対応）
            ext = nlu_extract_fields(text)

            # 対面有無
            if not data.get("in_person") and ext.in_person:
                data["in_person"] = ext.in_person
            # 業者連絡先
            if not data.get("vendor_contact") and ext.vendor_contact:
                data["vendor_contact"] = ext.vendor_contact
            # 受取・支払
            if not data.get("amount_received") and ext.amount_received:
                data["amount_received"] = ext.amount_received
            if not data.get("amount_paid") and ext.amount_paid:
                data["amount_paid"] = ext.amount_paid

            # 不足を列挙
            missing = []
            if not data.get("in_person"): missing.append("A) 対面取引の有無（あり/なし）")
            if not data.get("vendor_contact"): missing.append("B) 業者の連絡先（電話番号 or LINE/Twitter/Signal等のID）")
            if not data.get("amount_received"): missing.append("C) これまでに受け取っている合計金額（概算でOK）")
            if not data.get("amount_paid"): missing.append("D) これまでに払っている合計金額（概算でOK）")

            if missing:
                msg = "ありがとうございます。続けて、以下を教えてください。\n" + "\n".join(missing)
                reply(event.reply_token, msg)
                log_turn(user_id, "ASK_MISSING", text, msg)
                continue

            # すべて揃った → サマリー＋確認待ち
            state["stage"] = "CONFIRM"
            set_session(user_id, state)
            summary = build_summary(data)
            reply(event.reply_token, summary)
            log_turn(user_id, "CONFIRM", text, summary)
            continue

        # CONFIRM：OKなら最終案内、修正なら反映して再提示
        if state["stage"] == "CONFIRM":
            data = state.setdefault("data", {})
            res = nlu_confirm(text)

            if res.decision == "approve":
                # 最終案内
                reply(event.reply_token, FINAL_MSG)
                log_turn(user_id, "DONE", text, FINAL_MSG)
                state["stage"] = "DONE"
                set_session(user_id, state)
                continue

            if res.decision == "fix":
                # パッチ適用
                patch = res.patch or {}
                for k, v in patch.items():
                    if v:
                        data[k] = v
                # vendor修正があればカテゴリ再判定
                if "vendor" in patch and patch["vendor"]:
                    data["category"] = classify_vendor(data["vendor"] or "")
                summary = build_summary(data)
                reply(event.reply_token, summary)
                log_turn(user_id, "CONFIRM_AGAIN", text, summary)
                continue

            # 不明 → 案内
            msg = "恐れ入ります。上記内容で問題なければ「問題なし」または「OK」等とご返信ください。修正があれば具体的にお知らせください。"
            reply(event.reply_token, msg)
            log_turn(user_id, "CONFIRM_PROMPT", text, msg)
            continue

        # DONE：電話時間の調整
        if state["stage"] == "DONE":
            msg = "ご返信ありがとうございます。折り返しのお電話のご都合の良い時間をお知らせください。"
            reply(event.reply_token, msg)
            log_turn(user_id, "AFTER_DONE", text, msg)
            continue

    return "OK"
