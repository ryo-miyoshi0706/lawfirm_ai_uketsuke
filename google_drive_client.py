# google_drive_client.py
"""
業者DBの取得ユーティリティ。
まずはローカルファイル（環境変数 VENDOR_SHEET_PATH）を優先。
なければ Google Drive から取得（本番運用時に有効化）。
戻り値：pandas.DataFrame（列: name, category, aliases などを想定）
"""
from __future__ import annotations
import os
import io
import pandas as pd
from typing import Optional

# --- Google Drive 用（必要時に使用） ---
from google.oauth2.service_account import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseDownload

def load_vendor_dataframe() -> pd.DataFrame:
    # 1) ローカル優先
    local_path = os.getenv("VENDOR_SHEET_PATH")
    if local_path and os.path.exists(local_path):
        return _read_any_table(local_path)

    # 2) Google Drive（任意）
    file_id = os.getenv("VENDOR_SHEET_FILE_ID")
    if file_id:
        df = _download_from_drive_as_xlsx(file_id)
        if df is not None:
            return df

    # フォールバック：空のDataFrame
    return pd.DataFrame(columns=["name", "category", "aliases"])

def _read_any_table(path: str) -> pd.DataFrame:
    if path.lower().endswith(".xlsx") or path.lower().endswith(".xls"):
        df = pd.read_excel(path)
    elif path.lower().endswith(".csv"):
        df = pd.read_csv(path)
    else:
        raise ValueError("Unsupported vendor sheet format. Use .xlsx or .csv")
    # 列の正規化
    cols = {c.lower().strip(): c for c in df.columns}
    rename = {}
    for want in ["name", "category", "aliases"]:
        # だいたいの日本語列名にも対応
        candidates = [
            want,
            {"name": "業者名", "category": "カテゴリ", "aliases": "別名"}.get(want, want),
        ]
        found = None
        for cand in candidates:
            for k in cols:
                if cand == k:
                    found = cols[k]; break
            if found: break
        if found:
            rename[found] = want
    df = df.rename(columns=rename)
    for col in ["name", "category", "aliases"]:
        if col not in df.columns:
            df[col] = ""
    # 欠損除去・文字列化
    df["name"] = df["name"].astype(str).str.strip()
    df["category"] = df["category"].astype(str).str.strip()
    df["aliases"] = df["aliases"].astype(str).fillna("")
    return df[["name", "category", "aliases"]]

def _download_from_drive_as_xlsx(file_id: str) -> Optional[pd.DataFrame]:
    creds_path = os.getenv("GOOGLE_APPLICATION_CREDENTIALS")
    if not creds_path or not os.path.exists(creds_path):
        return None
    scopes = ["https://www.googleapis.com/auth/drive.readonly"]
    creds = Credentials.from_service_account_file(creds_path, scopes=scopes)
    service = build("drive", "v3", credentials=creds)
    request = service.files().export_media(fileId=file_id, mimeType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    fh = io.BytesIO()
    downloader = MediaIoBaseDownload(fh, request)
    done = False
    while not done:
        status, done = downloader.next_chunk()
    fh.seek(0)
    # 一時的にBytesIOをread_excelへ
    df = pd.read_excel(fh)
    # 列正規化
    return _read_any_table_from_df(df)

def _read_any_table_from_df(df: pd.DataFrame) -> pd.DataFrame:
    # _read_any_table と同等の列正規化
    df = df.copy()
    cols = {c.lower().strip(): c for c in df.columns}
    rename = {}
    for want in ["name", "category", "aliases"]:
        candidates = [
            want,
            {"name": "業者名", "category": "カテゴリ", "aliases": "別名"}.get(want, want),
        ]
        found = None
        for cand in candidates:
            for k in cols:
                if cand == k:
                    found = cols[k]; break
            if found: break
        if found:
            rename[found] = want
    df = df.rename(columns=rename)
    for col in ["name", "category", "aliases"]:
        if col not in df.columns:
            df[col] = ""
    df["name"] = df["name"].astype(str).str.strip()
    df["category"] = df["category"].astype(str).str.strip()
    df["aliases"] = df["aliases"].astype(str).fillna("")
    return df[["name", "category", "aliases"]]
