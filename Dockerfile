FROM python:3.12-slim

# ffmpeg 用于抽帧；headless OpenCV 无需图形库
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app.py processor.py ./
COPY static ./static

# 数据目录（上传视频 + 提取照片），可挂载卷持久化
RUN mkdir -p /app/data/inbox /app/data/outputs
VOLUME ["/app/data"]

ENV PORT=8000 \
    FPS=4 \
    HASH_THRESH=16 \
    BLUR_MIN=40.0 \
    THUMB_WIDTH=320
EXPOSE 8000

# 单 worker + 多线程：任务队列与任务状态保存在进程内存，多 worker 会不共享；
# 后台抽帧由独立 worker 线程串行处理，HTTP 请求由 gthread 线程池并发响应。
CMD ["gunicorn", "-w", "1", "--threads", "8", "--timeout", "120", \
     "--access-logfile", "-", "-b", "0.0.0.0:8000", "app:app"]
