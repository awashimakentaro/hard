#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
USB カメラ + GPIO ボタン撮影 完全版
- スレッドで常時キャプチャし、常に「最新フレーム」を保持
- 押下後「次に到着した新フレーム」を待って保存（古いコマの保存防止）
- 連打吸収（最小間隔）
- 画像保存時は np.copy() で独立化
- MJPG/解像度/FPS指定、バッファ縮小
- libjpeg の Corrupt JPEG warnings を cap.read()/grab() 周りだけ一時ミュート
"""

import os, sys, time, threading
from contextlib import contextmanager
from pathlib import Path
from datetime import datetime

import cv2
import numpy as np
from gpiozero import Button
from signal import pause

# ========= ユーザー設定 =========
GPIO_PIN       = 17                        # 使うGPIO（BCM番号）
SAVE_DIR       = Path.home() / "ken/image"
WIDTH, HEIGHT  = 1280, 720                # 解像度（遅延が気になるなら下げる）
FPS            = 30                       # FPS
MIN_INTERVAL   = 0.35                     # 連打時の最小間隔（秒）
USE_MJPG       = True                     # MJPG を使う（軽量・低遅延）/ Falseならデフォルト
CAM_INDEX      = 0                        # /dev/video0
# =================================

SAVE_DIR.mkdir(parents=True, exist_ok=True)

# ---- libjpeg 警告を一時的に黙らせるユーティリティ ----
@contextmanager
def suppress_stderr():
    """
    Cライブラリ（libjpegなど）が直接書く stderr も含め、一時的に /dev/null へ捨てる
    """
    fd_stderr = sys.stderr.fileno()
    saved = os.dup(fd_stderr)
    try:
        with open(os.devnull, 'w') as devnull:
            os.dup2(devnull.fileno(), fd_stderr)
        yield
    finally:
        os.dup2(saved, fd_stderr)
        os.close(saved)

# ---- カメラ初期化 ----
cap = cv2.VideoCapture(CAM_INDEX, cv2.CAP_V4L2)  # V4L2 指定が安定しやすい
if not cap.isOpened():
    raise RuntimeError("USBカメラをオープンできませんでした。/dev/video0 を確認してください。")

# 低遅延寄りの設定
cap.set(cv2.CAP_PROP_FRAME_WIDTH,  WIDTH)
cap.set(cv2.CAP_PROP_FRAME_HEIGHT, HEIGHT)
cap.set(cv2.CAP_PROP_FPS, FPS)

if USE_MJPG:
    fourcc = cv2.VideoWriter_fourcc(*'MJPG')
    cap.set(cv2.CAP_PROP_FOURCC, fourcc)

# キューを短く（効かない環境もある）
cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)

# ---- 共有データ ----
latest_frame = None     # 最新フレーム（BGR）
latest_id    = 0        # フレームID（更新毎に+1）
lock         = threading.Lock()
running      = True

def capture_loop():
    """常時フレームを読み、最新だけ保持。libjpeg 警告はこの間だけ黙らせる。"""
    global latest_frame, latest_id
    # ウォームアップ：古いフレームを捨てる（ここも静かに）
    for _ in range(10):
        with suppress_stderr():
            cap.read()

    while running:
        with suppress_stderr():
            ret, frame = cap.read()
        if not ret:
            time.sleep(0.005)
            continue
        with lock:
            latest_frame = frame
            latest_id += 1

t = threading.Thread(target=capture_loop, daemon=True)
t.start()

# ---- GPIO ボタン ----
btn = Button(GPIO_PIN, pull_up=True, bounce_time=0.15)
_last_saved_at = 0.0

def wait_next_frame(prev_id, timeout=0.6):
    """
    prev_id より新しいフレームが来るまで待つ。
    戻り値: (fid, frame) / タイムアウト時は (None, None)
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with lock:
            fid = latest_id
            frame = latest_frame
        if fid > prev_id and frame is not None:
            return fid, np.copy(frame)  # 後続更新の影響を避けるため copy
        # キューを素早く進める（grabはデコードしないので高速）
        with suppress_stderr():
            cap.grab()
        time.sleep(0.005)
    return None, None

def on_press():
    """ボタン押下 -> “次に到着する新フレーム”を保存。"""
    global _last_saved_at

    now = time.monotonic()
    if now - _last_saved_at < MIN_INTERVAL:
        # 連打過多は無視（同一フレームの連続保存を避ける）
        return

    with lock:
        start_id = latest_id

    # 新フレームを待つ（古いコマ保存を避ける）
    new_id, frame = wait_next_frame(start_id, timeout=0.6)
    if frame is None:
        # タイムアウトしたら現時点の最新を保存（保険）
        with lock:
            if latest_frame is None:
                print("[WARN] まだフレームが取得できませんでした")
                return
            frame = np.copy(latest_frame)

    ts = datetime.now().strftime("%Y%m%d-%H%M%S.%f")
    path = SAVE_DIR / f"img_{ts}.jpg"
    ok = cv2.imwrite(str(path), frame)
    if ok:
        _last_saved_at = now
        print(f"[OK] Saved -> {path}", flush=True)
    else:
        print("[ERR] 画像保存に失敗しました")

btn.when_pressed = on_press

print(f"Ready. GPIO{GPIO_PIN} を押すと撮影します / 保存先: {SAVE_DIR}")
try:
    pause()  # 無限待機
except KeyboardInterrupt:
    print("\n[INFO] Ctrl+C detected. Shutting down gracefully...")
finally:
    running = False
    t.join(timeout=0.5)
    cap.release()
    print("[INFO] Camera released. Bye.")
