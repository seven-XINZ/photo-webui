"""抽帧、感知哈希去重与清晰度选帧，导出照片并写入 meta.json。"""
import os
import re
import glob
import json
import shutil
import subprocess
import tempfile
from datetime import datetime

import cv2
import numpy as np


def safe_name(name: str) -> str:
    """把文件名安全化：保留中文，替换路径/特殊字符与空白。"""
    stem = os.path.splitext(os.path.basename(name))[0]
    stem = re.sub(r'[\\/:*?"<>|\s]+', "_", stem).strip("_")
    return stem or "video"


def _dhash(gray: np.ndarray, size: int = 16) -> np.ndarray:
    resized = cv2.resize(gray, (size + 1, size))
    return (resized[:, 1:] > resized[:, :-1]).flatten()


def _blur(gray: np.ndarray) -> float:
    return float(cv2.Laplacian(gray, cv2.CV_64F).var())


def _hamming(a: np.ndarray, b: np.ndarray) -> int:
    return int(np.count_nonzero(a != b))


def extract_frames(video_path: str, tmp_dir: str, fps: int = 4) -> list[str]:
    os.makedirs(tmp_dir, exist_ok=True)
    pattern = os.path.join(tmp_dir, "f%04d.jpg")
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-i", video_path,
         "-vf", f"fps={fps}", pattern],
        check=True,
    )
    return sorted(glob.glob(os.path.join(tmp_dir, "f*.jpg")))


def make_thumb(src_path: str, dst_path: str, width: int = 320, quality: int = 85) -> bool:
    """把原图等比缩到指定宽度并另存为缩略图；失败返回 False。先写临时文件再原子替换。"""
    img = cv2.imread(src_path)
    if img is None:
        return False
    h, w = img.shape[:2]
    if w > width:
        scale = width / w
        img = cv2.resize(img, (width, max(1, round(h * scale))), interpolation=cv2.INTER_AREA)
    tmp_path = f"{dst_path}.tmp.jpg"
    if not cv2.imwrite(tmp_path, img, [cv2.IMWRITE_JPEG_QUALITY, quality]):
        return False
    os.replace(tmp_path, dst_path)
    return True


def probe_video(video_path: str) -> dict:
    """读取源视频元数据：分辨率、原始帧率、时长、文件大小。"""
    info = {"width": 0, "height": 0, "source_fps": 0.0, "duration_sec": 0.0, "size_bytes": 0}
    cap = cv2.VideoCapture(video_path)
    if cap.isOpened():
        w = cap.get(cv2.CAP_PROP_FRAME_WIDTH)
        h = cap.get(cv2.CAP_PROP_FRAME_HEIGHT)
        vfps = cap.get(cv2.CAP_PROP_FPS) or 0
        total = cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0
        info["width"] = int(w)
        info["height"] = int(h)
        info["source_fps"] = round(vfps, 2)
        info["duration_sec"] = round(total / vfps, 2) if vfps > 0 else 0.0
    cap.release()
    if os.path.exists(video_path):
        info["size_bytes"] = os.path.getsize(video_path)
    return info


def pick_photos(
    frames: list[str],
    hash_thresh: int = 16,
    blur_min: float = 40.0,
) -> list[dict]:
    """返回 [{src, blur, hash}]，已去重并剔除模糊转场。"""
    items = []
    for idx, f in enumerate(frames):
        img = cv2.imread(f)
        if img is None:
            continue
        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        items.append({"src": f, "idx": idx, "blur": _blur(gray), "hash": _dhash(gray)})

    clusters: list[list[dict]] = []
    for it in items:
        if not clusters:
            clusters.append([it])
            continue
        rep = max(clusters[-1], key=lambda x: x["blur"])
        if _hamming(it["hash"], rep["hash"]) <= hash_thresh:
            clusters[-1].append(it)
        else:
            clusters.append([it])

    picked = []
    for cl in clusters:
        best = max(cl, key=lambda x: x["blur"])
        if best["blur"] >= blur_min:
            picked.append(best)
    return picked


def process_video(
    video_path: str,
    out_dir: str,
    original_name: str | None = None,
    fps: int = 4,
    hash_thresh: int = 16,
    blur_min: float = 40.0,
) -> dict:
    os.makedirs(out_dir, exist_ok=True)
    tmp_dir = tempfile.mkdtemp(prefix="frames_")
    probe = probe_video(video_path)
    try:
        frames = extract_frames(video_path, tmp_dir, fps=fps)
        picked = pick_photos(frames, hash_thresh=hash_thresh, blur_min=blur_min)

        photos = []
        for i, p in enumerate(picked, 1):
            dst = os.path.join(out_dir, f"照片_{i:02d}.jpg")
            img = cv2.imread(p["src"])
            cv2.imwrite(dst, img, [cv2.IMWRITE_JPEG_QUALITY, 95])
            photos.append({
                "file": os.path.basename(dst),
                "blur": round(p["blur"], 1),
                "frame": p["idx"],
                "time": round(p["idx"] / fps, 2),
            })

        meta = {
            "original_name": original_name or os.path.basename(video_path),
            "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "fps": fps,
            "frame_count": len(frames),
            "photo_count": len(photos),
            "width": probe["width"],
            "height": probe["height"],
            "source_fps": probe["source_fps"],
            "duration_sec": probe["duration_sec"],
            "size_bytes": probe["size_bytes"],
            "photos": photos,
        }
        with open(os.path.join(out_dir, "meta.json"), "w", encoding="utf-8") as f:
            json.dump(meta, f, ensure_ascii=False, indent=2)
        return meta
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
