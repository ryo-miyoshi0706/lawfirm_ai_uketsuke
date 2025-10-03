#!/usr/bin/env bash
set -euo pipefail

# venv（必要なら）
if [ ! -d ".venv" ]; then
  python -m venv .venv
fi
source .venv/bin/activate || source .venv/Scripts/activate

# 依存関係
pip install --upgrade pip
pip install -r requirements.txt

# 必須ENV確認
: "${LINE_CHANNEL_SECRET:?Need to set LINE_CHANNEL_SECRET}"
: "${LINE_CHANNEL_ACCESS_TOKEN:?Need to set LINE_CHANNEL_ACCESS_TOKEN}"

# 任意ENV（LLM/Drive/DB）
export OPENAI_API_KEY="${OPENAI_API_KEY:-}"
export VENDOR_SHEET_PATH="${VENDOR_SHEET_PATH:-}" # 例: ./vendors.xlsx
export DATABASE_URL="${DATABASE_URL:-sqlite:///./app.db}"

# 起動
exec uvicorn main:app --host 0.0.0.0 --port 8000 --reload
