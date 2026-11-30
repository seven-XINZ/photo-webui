"""WebUI 后端：上传视频 → 抽帧去重 → 按视频名单独目录存储 → 画廊预览。"""
import os
import io
import csv
import re
import json
import glob
import shutil
import queue
import uuid
import threading
import zipfile
from datetime import datetime
from urllib.parse import quote
from pathlib import Path

from flask import Flask, request, jsonify, send_from_directory, send_file, abort, Response
from werkzeug.exceptions import RequestEntityTooLarge

import processor

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
INBOX_DIR = DATA_DIR / "inbox"        # 目录内待处理的现有视频
OUTPUT_DIR = DATA_DIR / "outputs"     # 每个视频一个独立目录：源视频 + 照片 + meta
INBOX_DIR.mkdir(parents=True, exist_ok=True)
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

ALLOWED_EXT = {".mp4", ".mov", ".avi", ".mkv", ".webm"}
IMG_EXT = {".jpg", ".jpeg", ".png"}
MAX_UPLOAD_MB = int(os.environ.get("MAX_UPLOAD_MB", "500"))


def _allowed_video(name: str) -> bool:
    return os.path.splitext(name)[1].lower() in ALLOWED_EXT

# 抽帧 / 去重 / 清晰度阈值，可用环境变量调整
FPS = int(os.environ.get("FPS", "4"))
HASH_THRESH = int(os.environ.get("HASH_THRESH", "16"))
BLUR_MIN = float(os.environ.get("BLUR_MIN", "40.0"))

app = Flask(__name__, static_folder="static", static_url_path="/static")
app.config["MAX_CONTENT_LENGTH"] = MAX_UPLOAD_MB * 1024 * 1024


@app.errorhandler(RequestEntityTooLarge)
def _too_large(_e):
    return jsonify({"error": f"上传文件超过大小上限（{MAX_UPLOAD_MB}MB）"}), 413

# ---------- 后台任务队列（内存 + 单 worker 串行处理，CPU 密集避免争抢） ----------
task_queue: "queue.Queue[dict]" = queue.Queue(maxsize=200)
_tasks: dict[str, dict] = {}
_tasks_lock = threading.Lock()
# 只保留最近 N 条任务记录，避免内存无限增长
TASK_KEEP = 100


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _new_task(kind: str, title: str) -> dict:
    record = {
        "id": uuid.uuid4().hex[:12],
        "kind": kind,
        "title": title,
        "status": "queued",        # queued / processing / done / error
        "stage": "排队等待",
        "message": "已加入处理队列",
        "result": None,
        "error": None,
        "dir": None,
        "created_at": _now(),
        "updated_at": _now(),
    }
    with _tasks_lock:
        _tasks[record["id"]] = record
        # 裁剪旧记录
        if len(_tasks) > TASK_KEEP:
            old = sorted(_tasks.values(), key=lambda r: r["created_at"])[: len(_tasks) - TASK_KEEP]
            for r in old:
                _tasks.pop(r["id"], None)
    return record


def _set_stage(record: dict, stage: str, message: str) -> None:
    record["stage"] = stage
    record["message"] = message
    record["updated_at"] = _now()


def _build_result(meta: dict, dir_name: str) -> dict:
    source = meta.get("source_video")
    return {
        "dir": dir_name,
        "original_name": meta["original_name"],
        "created_at": meta["created_at"],
        "photo_count": meta["photo_count"],
        "frame_count": meta.get("frame_count"),
        "duration_sec": meta.get("duration_sec", 0),
        "width": meta.get("width", 0),
        "height": meta.get("height", 0),
        "size_bytes": meta.get("size_bytes", 0),
        "source_video": source,
        "source_url": f"/outputs/{dir_name}/{source}" if source else None,
        "photos": _public_photos(meta, dir_name),
    }


def _run_task(record: dict) -> None:
    kind = record["kind"]
    try:
        if kind == "upload":
            p = record["payload"]
            _set_stage(record, "处理中", "复制源视频并抽帧去重…")
            meta = _process_into_dir(p["tmp_video"], p["custom_name"], p["out_dir"],
                                     p["fps"], p["ht"], p["bm"], ext=p["ext"])
            if os.path.exists(p["tmp_video"]):
                os.unlink(p["tmp_video"])
            record["dir"] = p["out_dir"].name
            record["result"] = _build_result(meta, p["out_dir"].name)

        elif kind == "existing":
            p = record["payload"]
            _set_stage(record, "处理中", "复制源视频并抽帧去重…")
            meta = _process_into_dir(p["src"], p["custom_name"], p["out_dir"],
                                     p["fps"], p["ht"], p["bm"], ext=p["ext"])
            record["dir"] = p["out_dir"].name
            record["result"] = _build_result(meta, p["out_dir"].name)

        elif kind == "reprocess":
            p = record["payload"]
            _set_stage(record, "处理中", "重新抽帧去重…")
            for old in p["dir_path"].glob("*.jpg"):
                old.unlink()
            _clear_thumbs(p["dir_path"])
            meta = _process_into_dir(p["src"], p["original_name"], p["dir_path"],
                                     p["fps"], p["ht"], p["bm"], ext=p["ext"])
            record["dir"] = p["dir_path"].name
            record["result"] = _build_result(meta, p["dir_path"].name)
        else:
            raise ValueError(f"未知任务类型：{kind}")

        record["status"] = "done"
        _set_stage(record, "完成", f"提取 {record['result']['photo_count']} 张照片")
    except Exception as e:  # 任务失败不拖垮 worker
        record["status"] = "error"
        record["error"] = f"{type(e).__name__}: {e}"
        _set_stage(record, "失败", record["error"])
    finally:
        record["updated_at"] = _now()


def _worker_loop() -> None:
    while True:
        record = task_queue.get()
        try:
            _run_task(record)
        except Exception as e:  # 兜底
            record["status"] = "error"
            record["error"] = f"{type(e).__name__}: {e}"
        finally:
            task_queue.task_done()


_worker_thread = threading.Thread(target=_worker_loop, daemon=True)
_worker_thread.start()



def _unique_output_dir(base: str) -> Path:
    """同名视频不覆盖：base 已存在时追加 -2、-3 ..."""
    cand = OUTPUT_DIR / base
    if not cand.exists():
        return cand
    n = 2
    while (OUTPUT_DIR / f"{base}-{n}").exists():
        n += 1
    return OUTPUT_DIR / f"{base}-{n}"


THUMB_WIDTH = int(os.environ.get("THUMB_WIDTH", "320"))
THUMB_DIR = "thumbs"


def _clear_thumbs(out_dir: Path) -> None:
    """清空目录内缩略图缓存（重处理前调用，避免旧缓存与新原图不一致）。"""
    tdir = out_dir / THUMB_DIR
    if tdir.is_dir():
        shutil.rmtree(tdir, ignore_errors=True)


def _public_photos(meta: dict, dir_name: str) -> list[dict]:
    return [
        {**p,
         "url": f"/outputs/{dir_name}/{p['file']}",
         "thumb": f"/outputs/{dir_name}/{THUMB_DIR}/{p['file']}"}
        for p in meta["photos"]
    ]


def _read_params():
    """从 JSON / 表单读取处理阈值，带回退默认与范围校验。"""
    body = request.get_json(silent=True) or {}

    def _get(key, default, cast):
        v = body.get(key, request.form.get(key, default))
        try:
            return cast(v)
        except (TypeError, ValueError):
            return default

    fps = max(1, min(12, _get("fps", FPS, int)))
    hash_thresh = max(0, min(64, _get("hash_thresh", HASH_THRESH, int)))
    blur_min = max(0.0, _get("blur_min", BLUR_MIN, float))
    return fps, hash_thresh, blur_min


def _load_meta(dir_name: str):
    p = OUTPUT_DIR / dir_name / "meta.json"
    if not p.exists():
        return None
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return None


def _save_meta(dir_name: str, meta: dict) -> None:
    with open(OUTPUT_DIR / dir_name / "meta.json", "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)


@app.route("/")
def index():
    return send_from_directory(app.static_folder, "index.html")


def _process_into_dir(src_video: str, original_name: str, out_dir: Path,
                      fps: int | None = None, hash_thresh: int | None = None,
                      blur_min: float | None = None, ext: str | None = None) -> dict:
    """把源视频归入独立目录并抽帧处理；视频与照片存放在一起。"""
    out_dir.mkdir(parents=True, exist_ok=True)
    ext = (ext or os.path.splitext(src_video)[1]).lower()
    saved_video = out_dir / f"source{ext}"
    if os.path.abspath(src_video) != os.path.abspath(saved_video):
        shutil.copy2(src_video, saved_video)

    meta = processor.process_video(
        str(saved_video), str(out_dir), original_name=original_name,
        fps=fps if fps is not None else FPS,
        hash_thresh=hash_thresh if hash_thresh is not None else HASH_THRESH,
        blur_min=blur_min if blur_min is not None else BLUR_MIN,
    )
    meta["source_video"] = saved_video.name
    _save_meta(out_dir.name, meta)
    return meta


@app.route("/api/upload", methods=["POST"])
def upload():
    if "video" not in request.files:
        return jsonify({"error": "未选择视频文件"}), 400
    file = request.files["video"]
    if not file.filename:
        return jsonify({"error": "文件名为空"}), 400

    ext = os.path.splitext(file.filename)[1].lower()
    if ext not in ALLOWED_EXT:
        return jsonify({"error": f"不支持的视频格式：{ext}"}), 400

    # 自定义名称：同时作为展示名与目录名；留空则回退原文件名
    custom_name = (request.form.get("name") or "").strip() or file.filename
    base = processor.safe_name(custom_name)
    out_dir = _unique_output_dir(base)
    fps, ht, bm = _read_params()

    # 先落临时文件，再交后台 worker 归入独立目录并抽帧
    tmp_video = OUTPUT_DIR / f".tmp_{base}_{uuid.uuid4().hex[:6]}{ext}"
    file.save(tmp_video)

    try:
        record = _new_task("upload", custom_name)
        record["payload"] = {
            "tmp_video": str(tmp_video), "custom_name": custom_name, "out_dir": out_dir,
            "fps": fps, "ht": ht, "bm": bm, "ext": ext,
        }
        task_queue.put_nowait(record)
    except queue.Full:
        if tmp_video.exists():
            tmp_video.unlink()
        return jsonify({"error": "任务队列已满，请稍后再试"}), 429
    except Exception as e:  # 入队失败也要清掉临时文件，避免残留
        if tmp_video.exists():
            tmp_video.unlink()
        return jsonify({"error": f"提交任务失败：{type(e).__name__}"}), 500

    return jsonify({"task_id": record["id"], "status": record["status"]})


@app.route("/api/task/<task_id>", methods=["GET"])
def get_task(task_id):
    with _tasks_lock:
        record = _tasks.get(task_id)
    if not record:
        abort(404)
    return jsonify({
        "id": record["id"], "kind": record["kind"], "title": record["title"],
        "status": record["status"], "stage": record["stage"], "message": record["message"],
        "error": record["error"], "dir": record["dir"],
        "created_at": record["created_at"], "updated_at": record["updated_at"],
        "result": record["result"],
    })


@app.route("/api/tasks", methods=["GET"])
def list_tasks():
    with _tasks_lock:
        items = sorted(_tasks.values(), key=lambda r: r["created_at"], reverse=True)
    return jsonify({"tasks": [
        {"id": r["id"], "kind": r["kind"], "title": r["title"], "status": r["status"],
         "stage": r["stage"], "message": r["message"], "dir": r["dir"],
         "created_at": r["created_at"], "updated_at": r["updated_at"]}
        for r in items
    ]})


@app.route("/api/inbox", methods=["GET"])
def list_inbox():
    """列出目录内待处理的现有视频。"""
    items = []
    for f in sorted(INBOX_DIR.iterdir()):
        if f.is_file() and _allowed_video(f.name):
            items.append({
                "filename": f.name,
                "size_mb": round(f.stat().st_size / 1024 / 1024, 2),
                "mtime": __import__("datetime").datetime.fromtimestamp(
                    f.stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
            })
    return jsonify({"videos": items})


@app.route("/api/process-existing", methods=["POST"])
def process_existing():
    """选择目录内现有视频进行处理，视频与照片存入同一独立目录。"""
    body = request.get_json(silent=True) or {}
    filename = (body.get("filename") or "").strip()
    if not filename:
        return jsonify({"error": "缺少文件名"}), 400
    if "/" in filename or ".." in filename:
        return jsonify({"error": "非法文件名"}), 400

    src = INBOX_DIR / filename
    if not src.exists():
        return jsonify({"error": "视频不存在于目录中"}), 404
    if not _allowed_video(filename):
        return jsonify({"error": "不支持的视频格式"}), 400

    custom_name = (body.get("name") or "").strip() or filename
    base = processor.safe_name(custom_name)
    out_dir = _unique_output_dir(base)
    fps, ht, bm = _read_params()

    record = _new_task("existing", custom_name)
    record["payload"] = {
        "src": str(src), "custom_name": custom_name, "out_dir": out_dir,
        "fps": fps, "ht": ht, "bm": bm, "ext": os.path.splitext(filename)[1].lower(),
    }
    try:
        task_queue.put_nowait(record)
    except queue.Full:
        return jsonify({"error": "任务队列已满，请稍后再试"}), 429

    return jsonify({"task_id": record["id"], "status": record["status"]})


@app.route("/api/videos", methods=["GET"])
def list_videos():
    result = []
    for meta_path in sorted(glob.glob(str(OUTPUT_DIR / "*/meta.json")), reverse=True):
        dir_name = os.path.basename(os.path.dirname(meta_path))
        try:
            with open(meta_path, encoding="utf-8") as f:
                meta = json.load(f)
            result.append({
                "dir": dir_name,
                "original_name": meta["original_name"],
                "created_at": meta["created_at"],
                "photo_count": meta["photo_count"],
                "source_video": meta.get("source_video"),
                "duration_sec": meta.get("duration_sec", 0),
                "width": meta.get("width", 0),
                "height": meta.get("height", 0),
                "size_bytes": meta.get("size_bytes", 0),
                "cover": f"/outputs/{dir_name}/{THUMB_DIR}/{meta['photos'][0]['file']}" if meta["photos"] else None,
            })
        except (OSError, json.JSONDecodeError, IndexError):
            continue
    return jsonify({"videos": result})


@app.route("/api/video/<dir_name>", methods=["GET"])
def get_video(dir_name):
    # 防目录穿越
    if "/" in dir_name or ".." in dir_name:
        abort(400)
    meta = _load_meta(dir_name)
    if not meta:
        abort(404)
    source = meta.get("source_video")
    return jsonify({
        "dir": dir_name,
        "original_name": meta["original_name"],
        "created_at": meta["created_at"],
        "photo_count": meta["photo_count"],
        "frame_count": meta.get("frame_count"),
        "duration_sec": meta.get("duration_sec", 0),
        "width": meta.get("width", 0),
        "height": meta.get("height", 0),
        "size_bytes": meta.get("size_bytes", 0),
        "source_video": source,
        "source_url": f"/outputs/{dir_name}/{source}" if source else None,
        "photos": _public_photos(meta, dir_name),
    })


def _dir_disk_bytes(d: Path) -> int:
    """目录内全部文件实际占用字节（照片 + 缩略图 + 源视频）。"""
    total = 0
    if not d.is_dir():
        return 0
    for f in d.rglob("*"):
        if f.is_file():
            try:
                total += f.stat().st_size
            except OSError:
                pass
    return total


def _safe_dir(dir_name: str) -> Path:
    if "/" in dir_name or ".." in dir_name:
        abort(400)
    p = OUTPUT_DIR / dir_name
    if not p.is_dir():
        abort(404)
    return p


def _zip_dir(dir_path: Path, arc_root: str, include_video: bool, files: list[str] | None = None) -> io.BytesIO:
    wanted = set(files) if files else None
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(dir_path.glob("*.jpg")):
            if wanted and f.name not in wanted:
                continue
            z.write(f, f"{arc_root}/{f.name}")
        if include_video:
            for v in sorted(dir_path.iterdir()):
                if v.is_file() and v.suffix.lower() != ".jpg" and v.name != "meta.json":
                    z.write(v, f"{arc_root}/{v.name}")
    buf.seek(0)
    return buf


@app.route("/api/video/<dir_name>/zip", methods=["GET"])
def download_video_zip(dir_name):
    d = _safe_dir(dir_name)
    meta = _load_meta(dir_name) or {}
    include_video = request.args.get("include_video") == "1"
    files_arg = request.args.get("files")
    files = [x for x in files_arg.split(",") if x] if files_arg else None
    buf = _zip_dir(d, processor.safe_name(meta.get("original_name", dir_name)), include_video, files)
    download_name = f"{processor.safe_name(meta.get('original_name', dir_name))}_照片.zip"
    return send_file(buf, mimetype="application/zip", as_attachment=True,
                     download_name=download_name)


@app.route("/api/videos/zip-all", methods=["GET"])
def download_all_zip():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for d in sorted(OUTPUT_DIR.iterdir()):
            if d.is_dir():
                for f in sorted(d.glob("*.jpg")):
                    z.write(f, f"{d.name}/{f.name}")
    buf.seek(0)
    return send_file(buf, mimetype="application/zip", as_attachment=True,
                     download_name="全部视频照片.zip")


@app.route("/api/video/<dir_name>/photo/<file>", methods=["DELETE"])
def delete_photo(dir_name, file):
    d = _safe_dir(dir_name)
    if "/" in file or ".." in file:
        abort(400)
    if os.path.splitext(file)[1].lower() not in IMG_EXT:
        abort(400)
    meta = _load_meta(dir_name)
    if not meta or not any(p["file"] == file for p in meta["photos"]):
        abort(404)

    photo = d / file
    if photo.exists():
        photo.unlink()
    thumb = d / THUMB_DIR / file
    if thumb.exists():
        thumb.unlink()

    meta["photos"] = [p for p in meta["photos"] if p["file"] != file]
    meta["photo_count"] = len(meta["photos"])
    _save_meta(dir_name, meta)
    return jsonify({"photo_count": meta["photo_count"],
                    "photos": _public_photos(meta, dir_name)})


@app.route("/api/video/<dir_name>", methods=["DELETE"])
def delete_video(dir_name):
    d = _safe_dir(dir_name)
    shutil.rmtree(d)
    return jsonify({"ok": True, "dir": dir_name})


@app.route("/api/video/<dir_name>/reprocess", methods=["POST"])
def reprocess_video(dir_name):
    d = _safe_dir(dir_name)
    meta = _load_meta(dir_name)
    if not meta:
        abort(404)

    # 定位目录内源视频
    source_name = meta.get("source_video")
    source = d / source_name if source_name else None
    if not source or not source.exists():
        candidates = list(d.glob("source.*"))
        bare = d / "source"
        if bare.exists():
            candidates.append(bare)
        source = candidates[0] if candidates else None
    if not source:
        return jsonify({"error": "目录内未找到源视频"}), 400

    fps, ht, bm = _read_params()
    original_name = meta.get("original_name") or source.name

    record = _new_task("reprocess", original_name)
    record["payload"] = {
        "src": str(source), "original_name": original_name, "dir_path": d,
        "fps": fps, "ht": ht, "bm": bm, "ext": os.path.splitext(source.name)[1],
    }
    try:
        task_queue.put_nowait(record)
    except queue.Full:
        return jsonify({"error": "任务队列已满，请稍后再试"}), 429

    return jsonify({"task_id": record["id"], "status": record["status"]})


@app.route("/api/stats", methods=["GET"])
def stats():
    videos, total_photos, total_bytes = [], 0, 0
    for meta_path in sorted(glob.glob(str(OUTPUT_DIR / "*/meta.json")), reverse=True):
        dir_name = os.path.basename(os.path.dirname(meta_path))
        try:
            with open(meta_path, encoding="utf-8") as f:
                meta = json.load(f)
        except (OSError, json.JSONDecodeError):
            continue
        photos = meta.get("photos", [])
        size = _dir_disk_bytes(OUTPUT_DIR / dir_name)
        total_photos += len(photos)
        total_bytes += size
        videos.append({
            "dir": dir_name,
            "original_name": meta.get("original_name", dir_name),
            "photo_count": len(photos),
            "duration_sec": meta.get("duration_sec", 0),
            "width": meta.get("width", 0),
            "height": meta.get("height", 0),
            "size_bytes": size,
        })
    return jsonify({
        "video_count": len(videos),
        "photo_count": total_photos,
        "total_bytes": total_bytes,
        "videos": videos,
    })


@app.route("/api/video/<dir_name>/photos", methods=["DELETE"])
def delete_photos(dir_name):
    d = _safe_dir(dir_name)
    meta = _load_meta(dir_name)
    if not meta:
        abort(404)
    body = request.get_json(silent=True) or {}
    files = body.get("files") or []
    removed = 0
    kept = []
    for p in meta["photos"]:
        bad = ("/" in p["file"] or ".." in p["file"]
               or os.path.splitext(p["file"])[1].lower() not in IMG_EXT)
        if p["file"] in files and not bad:
            f = d / p["file"]
            if f.exists():
                f.unlink()
            t = d / THUMB_DIR / p["file"]
            if t.exists():
                t.unlink()
            removed += 1
        else:
            kept.append(p)
    meta["photos"] = kept
    meta["photo_count"] = len(kept)
    _save_meta(dir_name, meta)
    return jsonify({"removed": removed, "photo_count": len(kept),
                    "photos": _public_photos(meta, dir_name)})


@app.route("/api/video/<dir_name>/csv", methods=["GET"])
def export_csv(dir_name):
    d = _safe_dir(dir_name)
    meta = _load_meta(dir_name)
    if not meta:
        abort(404)
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["文件名", "时间戳(秒)", "帧号", "清晰度(Laplacian方差)"])
    for p in meta["photos"]:
        writer.writerow([p["file"], p.get("time", ""), p.get("frame", ""), p.get("blur", "")])
    buf.seek(0)
    safe = processor.safe_name(meta.get("original_name", dir_name))
    ascii_name = re.sub(r"[^\x20-\x7e]", "", safe).strip() or "photos"
    encoded = quote(safe)
    return Response(
        buf.getvalue(),
        mimetype="text/csv; charset=utf-8",
        headers={"Content-Disposition":
                 f"attachment; filename=\"{ascii_name}.csv\"; filename*=UTF-8''{encoded}.csv"},
    )


def _safe_name_part(part: str) -> bool:
    return "/" not in part and ".." not in part


@app.route(f"/outputs/<dir_name>/{THUMB_DIR}/<file>")
def serve_thumb(dir_name, file):
    """现场生成并缓存缩略图到目录内 thumbs/，首次请求后直接命中缓存。"""
    if not _safe_name_part(dir_name) or not _safe_name_part(file):
        abort(400)
    if not file.lower().endswith((".jpg", ".jpeg", ".png")):
        abort(404)
    out = OUTPUT_DIR / dir_name
    src = out / file
    if not src.exists():
        abort(404)
    tdir = out / THUMB_DIR
    tdir.mkdir(exist_ok=True)
    tpath = tdir / file
    if not tpath.exists():
        if not processor.make_thumb(str(src), str(tpath), width=THUMB_WIDTH):
            abort(500)
    return send_from_directory(tdir, file)


@app.route("/outputs/<path:rel>")
def outputs(rel):
    return send_from_directory(OUTPUT_DIR, rel)


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "8000")), debug=False)
