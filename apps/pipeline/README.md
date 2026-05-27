# Pipeline RTSP Input

Pipeline đọc camera qua RTSP. Khi chạy full stack Docker, MediaMTX đã có sẵn trong `docker-compose.yml`.

Trong Docker, pipeline đọc stream nội bộ:

```env
CAMERA_SOURCES=rtsp://mediamtx:8554/mystream
```

Từ máy host, bạn publish camera/video vào MediaMTX bằng URL:

```text
rtsp://localhost:8554/mystream
```

## Chạy Full Stack

CPU-safe, dùng cho máy mới:

```bash
docker compose --env-file .env.app up --build -d
```

GPU:

```bash
docker compose --env-file .env.app -f docker-compose.yml -f docker-compose.gpu.yml up --build -d
```

## Tìm Tên Webcam Trên Windows

```bash
ffmpeg -list_devices true -f dshow -i dummy
```

Copy đúng tên thiết bị trong danh sách DirectShow, ví dụ `"Integrated Webcam"` hoặc `"HD Camera"`.

## Publish Webcam Bằng CPU Encoder

```powershell
ffmpeg -f dshow -rtbufsize 1024M -thread_queue_size 4096 `
  -framerate 30 -video_size 1280x720 -i video="HD Camera" `
  -c:v libx264 -preset ultrafast -tune zerolatency -crf 18 -maxrate 8000k -bufsize 16000k -g 30 `
  -f rtsp -rtsp_transport tcp rtsp://localhost:8554/mystream
```

## Publish Webcam Bằng NVIDIA Encoder

```powershell
ffmpeg -f dshow -rtbufsize 1024M -thread_queue_size 4096 `
  -framerate 30 -video_size 1280x720 -i video="HD Camera" `
  -vf "format=yuv420p" `
  -c:v h264_nvenc -preset p1 -tune ull -rc cbr -b:v 4000k -maxrate 4000k -bufsize 1000k -g 30 -bf 0 `
  -f rtsp -rtsp_transport tcp rtsp://localhost:8554/mystream
```

## Publish Video File Lặp Vô Hạn

```bash
ffmpeg -re -stream_loop -1 -i test_video.mp4 \
  -c:v libx264 -preset ultrafast -tune zerolatency \
  -rtsp_transport tcp -f rtsp rtsp://localhost:8554/mystream
```

## Chạy Pipeline Ngoài Docker

Chỉ dùng khi debug service riêng lẻ:

```bash
cd apps/pipeline
cp .env.local.example .env
uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```

Khi chạy ngoài Docker, `CAMERA_SOURCES` nên dùng host URL:

```env
CAMERA_SOURCES=rtsp://localhost:8554/mystream
```

## Debug Ảnh Gửi Sang AI Service

```bash
python scripts/collect_debug_images.py
```

## Optional BoT-SORT Tracker

Default tracking remains the lightweight in-repo centroid tracker:

```env
FACE_TRACKER_BACKEND=centroid
```

To try BoT-SORT locally:

```bash
pip install -r requirements-tracking.txt
```

Then set:

```env
FACE_TRACKER_BACKEND=botsort
BOTSORT_WITH_REID=false
```

If `boxmot` is not installed or BoT-SORT fails to initialize, the pipeline logs a warning and falls back to the centroid tracker.

For GPU ReID:

```env
FACE_TRACKER_BACKEND=botsort
BOTSORT_WITH_REID=true
BOTSORT_REID_WEIGHTS=osnet_x0_25_msmt17.pt
BOTSORT_DEVICE=cuda:0
BOTSORT_HALF=true
```
