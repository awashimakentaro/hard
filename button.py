#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import os, sys, time, threading
from contextlib import contextmanager
from pathlib import Path
from datetime import datetime

import cv2
import numpy as np
from gpiozero import Button
from signal import pause

# ========= 設定 =========
GPIO_PIN       = 17
SAVE_DIR       = Path.home() / "ken/image"   # ★ 顔の切り出し画像をここに直保存
WIDTH, HEIGHT  = 1280, 720
FPS            = 30
MIN_INTERVAL   = 0.35
USE_MJPG       = True
CAM_INDEX      = 1
DEVICE_NAME    = "raspi-usbcam-01"

# 顔判定のフィルタリング閾値（現場で調整しやすいよう定数化）
MIN_FACE_AREA_RATIO = 0.01    # フレームに対する相対面積が小さすぎるものは除外
MAX_FACE_AREA_RATIO = 0.45    # 画面を占有し過ぎる検出結果も除外
MIN_ASPECT_RATIO    = 0.75    # 顔の横幅/縦幅の比率の下限
MAX_ASPECT_RATIO    = 1.45    # 顔の横幅/縦幅の比率の上限
CENTER_MARGIN_X     = 0.08    # 顔の中心が画面端に寄り過ぎていたら除外
CENTER_MARGIN_Y     = 0.12

# 近めトリミング（必要に応じて微調整）
PAD_RATIO      = 0.18
TOP_BONUS      = 0.08
MAKE_SQUARE    = True
CLAMP_TO_IMAGE = True

# Firebase
FIREBASE_KEY   = "/home/pi/serviceAccountKey.json"
FIREBASE_BUCKET= "your-project-id.appspot.com"   # ←変更
FIRESTORE_COLL = "captures"
# ========================

SAVE_DIR.mkdir(parents=True, exist_ok=True)

@contextmanager
def suppress_stderr():
    fd_stderr = sys.stderr.fileno()
    saved = os.dup(fd_stderr)
    try:
        with open(os.devnull, 'w') as devnull:
            os.dup2(devnull.fileno(), fd_stderr)
        yield
    finally:
        os.dup2(saved, fd_stderr)
        os.close(saved)

def _haarcascade_path():
    candidates = [
        "/usr/share/opencv4/haarcascades/haarcascade_frontalface_default.xml",
        "/usr/share/opencv/haarcascades/haarcascade_frontalface_default.xml",
        str(Path(cv2.__file__).parent / "data" / "haarcascade_frontalface_default.xml"),
    ]
    for p in candidates:
        if os.path.exists(p):
            return p
    raise FileNotFoundError("haarcascade_frontalface_default.xml が見つかりません。")

CASCADE_PATH = _haarcascade_path()
face_cascade = cv2.CascadeClassifier(CASCADE_PATH)

# Firebase init（失敗しても撮影は継続）
firebase_ok = False
try:
    import firebase_admin
    from firebase_admin import credentials, storage, firestore
    if not firebase_admin._apps:
        cred = credentials.Certificate(FIREBASE_KEY)
        firebase_admin.initialize_app(cred, {"storageBucket": FIREBASE_BUCKET})
    db = firestore.client()
    bucket = storage.bucket()
    firebase_ok = True
except Exception as e:
    print(f"[WARN] Firebase init failed: {e}. Firebase機能なしで続行。")

# Camera
cap = cv2.VideoCapture(CAM_INDEX, cv2.CAP_V4L2)
if not cap.isOpened():
    raise RuntimeError("USBカメラを開けません。/dev/video0 を確認。")

cap.set(cv2.CAP_PROP_FRAME_WIDTH,  WIDTH)
cap.set(cv2.CAP_PROP_FRAME_HEIGHT, HEIGHT)
cap.set(cv2.CAP_PROP_FPS, FPS)
if USE_MJPG:
    fourcc = cv2.VideoWriter_fourcc(*'MJPG')
    cap.set(cv2.CAP_PROP_FOURCC, fourcc)
cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)

# Shared frame
latest_frame = None
latest_id    = 0
lock         = threading.Lock()
running      = True

def capture_loop():
    global latest_frame, latest_id
    for _ in range(10):
        with suppress_stderr():
            cap.read()
    while running:
        with suppress_stderr():
            ret, frame = cap.read()
        if not ret:
            time.sleep(0.005); continue
        with lock:
            latest_frame = frame
            latest_id += 1

t = threading.Thread(target=capture_loop, daemon=True)
t.start()

# Face detect / expand
def detect_faces_bgr(img_bgr):
    gray = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2GRAY)
    faces = face_cascade.detectMultiScale(
        gray, scaleFactor=1.1, minNeighbors=5, minSize=(60,60),
        flags=cv2.CASCADE_SCALE_IMAGE
    )
    return faces

def filter_face_candidates(faces, img_shape):
    H, W = img_shape[:2]
    if H <= 0 or W <= 0 or not len(faces):
        return [], []

    filtered = []
    skipped = []
    frame_area = float(W * H)

    for idx, (x, y, w, h) in enumerate(faces):
        if w <= 0 or h <= 0:
            skipped.append((idx, 'invalid_dimensions'))
            continue
        area_ratio = (w * h) / frame_area
        if area_ratio < MIN_FACE_AREA_RATIO:
            skipped.append((idx, 'too_small'))
            continue
        if area_ratio > MAX_FACE_AREA_RATIO:
            skipped.append((idx, 'too_large'))
            continue
        aspect_ratio = w / h
        if aspect_ratio < MIN_ASPECT_RATIO or aspect_ratio > MAX_ASPECT_RATIO:
            skipped.append((idx, 'aspect_ratio_out_of_range'))
            continue
        cx_norm = (x + w / 2) / W
        cy_norm = (y + h / 2) / H
        if not (CENTER_MARGIN_X <= cx_norm <= 1 - CENTER_MARGIN_X):
            skipped.append((idx, 'too_far_side'))
            continue
        if not (CENTER_MARGIN_Y <= cy_norm <= 1 - CENTER_MARGIN_Y):
            skipped.append((idx, 'too_far_top_bottom'))
            continue
        score = area_ratio - (abs(cx_norm - 0.5) * 0.12) - (abs(cy_norm - 0.45) * 0.08)
        filtered.append((score, idx, (x, y, w, h)))

    filtered.sort(key=lambda item: item[0], reverse=True)
    ordered = [(idx, bbox) for _, idx, bbox in filtered]
    return ordered, skipped

def expand_box(x, y, w, h, img_w, img_h,
               pad_ratio=PAD_RATIO, top_bonus=TOP_BONUS,
               make_square=MAKE_SQUARE, clamp=CLAMP_TO_IMAGE):
    base = max(w, h)
    pad  = int(round(base * pad_ratio))

    if not make_square:
        x1 = x - pad
        y1 = y - pad - int(round(base * top_bonus))
        x2 = x + w + pad
        y2 = y + h + pad
        if clamp:
            x1 = max(0, x1); y1 = max(0, y1)
            x2 = min(img_w, x2); y2 = min(img_h, y2)
        return x1, y1, x2, y2

    side = int(round(max(w, h) + 2*pad))
    cx = x + w // 2
    cy = y + h // 2
    shift_up = int(round(base * top_bonus))
    x1 = cx - side // 2
    y1 = cy - side // 2 - shift_up
    x2 = x1 + side
    y2 = y1 + side

    if clamp:
        if x1 < 0: x2 -= x1; x1 = 0
        if y1 < 0: y2 -= y1; y1 = 0
        if x2 > img_w: x1 -= (x2 - img_w); x2 = img_w
        if y2 > img_h: y1 -= (y2 - img_h); y2 = img_h
        x1 = max(0, x1); y1 = max(0, y1)
        x2 = min(img_w, x2); y2 = min(img_h, y2)
    return x1, y1, x2, y2

# Save faces (no original) & Firebase
def save_faces_and_upload(ts_str, img_bgr, faces):
    if len(faces) == 0:
        print("[INFO] 顔が検出されなかったため保存しません。")
        # Firestoreに「顔なし」を記録したい場合はここで書く
        return

    H, W = img_bgr.shape[:2]
    filtered_faces, skipped = filter_face_candidates(faces, img_bgr.shape)
    for idx, reason in skipped:
        print(f"[DEBUG] 顔候補{idx}を除外: {reason}")
    if not filtered_faces:
        print("[INFO] 顔候補が条件を満たさず保存しません。")
        return

    face_infos = []
    uploaded_faces = []

    for save_idx, (orig_idx, (x, y, w, h)) in enumerate(filtered_faces):
        x1, y1, x2, y2 = expand_box(x, y, w, h, W, H)
        crop = img_bgr[y1:y2, x1:x2].copy()
        face_path = SAVE_DIR / f"face_{ts_str}_{save_idx:02d}.jpg"
        cv2.imwrite(str(face_path), crop)
        face_infos.append({
            "index": int(orig_idx),
            "bbox_raw": {"x": int(x), "y": int(y), "w": int(w), "h": int(h)},
            "bbox_expanded": {"x1": int(x1), "y1": int(y1), "x2": int(x2), "y2": int(y2)},
            "local_path": str(face_path),
        })
        print(f"[OK] Saved face -> {face_path}")

    if firebase_ok:
        try:
            for info in face_infos:
                p = Path(info["local_path"])
                blob = bucket.blob(f"captures/{DEVICE_NAME}/faces/{p.name}")
                blob.upload_from_filename(str(p))
                blob.make_public()
                uploaded_faces.append({
                    "index": info["index"],
                    "url": blob.public_url,
                    "path": blob.name,
                })

            doc = {
                "timestamp": datetime.utcnow(),
                "device": DEVICE_NAME,
                "faces": uploaded_faces,  # ★ 顔のみ
                "recognized": [],
                "crop_params": {
                    "pad_ratio": PAD_RATIO,
                    "top_bonus": TOP_BONUS,
                    "square": MAKE_SQUARE,
                }
            }
            db.collection(FIRESTORE_COLL).add(doc)
            print("[OK] Uploaded faces to Firebase & wrote Firestore")
        except Exception as e:
            print(f"[WARN] Firebase upload/write failed: {e}")

def wait_next_frame(prev_id, timeout=0.6):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with lock:
            fid = latest_id
            frame = latest_frame
        if fid > prev_id and frame is not None:
            return fid, np.copy(frame)
        with suppress_stderr():
            cap.grab()
        time.sleep(0.005)
    return None, None

# GPIO
btn = Button(GPIO_PIN, pull_up=True, bounce_time=0.15)
_last_saved_at = 0.0

def on_press():
    global _last_saved_at
    now = time.monotonic()
    if now - _last_saved_at < MIN_INTERVAL:
        return

    with lock:
        start_id = latest_id

    new_id, frame = wait_next_frame(start_id, timeout=0.6)
    if frame is None:
        with lock:
            if latest_frame is None:
                print("[WARN] まだフレームが取得できませんでした"); return
            frame = np.copy(latest_frame)

    ts = datetime.now().strftime("%Y%m%d-%H%M%S.%f")
    faces = detect_faces_bgr(frame)
    save_faces_and_upload(ts, frame, faces)
    _last_saved_at = now

btn.when_pressed = on_press

print(f"Ready. GPIO{GPIO_PIN} を押すと撮影（顔のみ {SAVE_DIR} に保存）")
try:
    pause()
except KeyboardInterrupt:
    print("\n[INFO] Ctrl+C detected. Shutting down gracefully...")
finally:
    running = False
    t.join(timeout=0.5)
    cap.release()
    print("[INFO] Camera released. Bye.")
