# Face Recognition Attendance

Monorepo cho hệ thống chấm công bằng camera với 4 service chính:

- `frontend`: dashboard người dùng.
- `backend`: nghiệp vụ, API, PostgreSQL, MinIO metadata.
- `ai_service`: nhận diện khuôn mặt, anti-spoofing, Qdrant.
- `pipeline`: đọc camera/RTSP, detect/track face, phát realtime bbox.

## Chạy Toàn Bộ Bằng Docker

Mặc định stack chạy bằng CPU để an toàn trên máy mới, không yêu cầu NVIDIA runtime.

```bash
cp .env.app.example .env.app
docker compose --env-file .env.app up --build -d
```

Nếu máy có NVIDIA GPU và đã cài NVIDIA Container Toolkit:

```bash
docker compose --env-file .env.app -f docker-compose.yml -f docker-compose.gpu.yml up --build -d
docker-c0mpose --env-file .env.app -f docker-compose.yml -f docker-compose.gpu.yml build 
docker compose --env-file .env.app -f docker-compose.yml -f docker-compose.gpu.yml up -d

```

Kiểm tra cấu hình trước khi chạy:

```bash
docker compose --env-file .env.app config
docker compose --env-file .env.app -f docker-compose.yml -f docker-compose.gpu.yml config
```

Tắt stack:

```bash
docker compose --env-file .env.app down
```

Xóa cả dữ liệu volume local:

```bash
docker compose --env-file .env.app down -v
```

## URL Sau Khi Chạy

- Frontend: http://localhost:3000
- Backend API docs: http://localhost:8000/docs
- Pipeline bbox WebSocket: ws://localhost:8002/ws/bbox
- MediaMTX RTSP: rtsp://localhost:8554/mystream
- MediaMTX WebRTC: http://localhost:8889/mystream/whep
- MinIO Console: http://localhost:9001
- Qdrant Dashboard: http://localhost:6333/dashboard

## Camera / RTSP

Stack đã có service `mediamtx`. Pipeline mặc định đọc:

```env
CAMERA_SOURCES=rtsp://mediamtx:8554/mystream
```

Từ máy host, đẩy camera hoặc video vào MediaMTX qua:

```text
rtsp://localhost:8554/mystream
```

Xem lệnh ffmpeg mẫu trong [apps/pipeline/README.md](apps/pipeline/README.md).

## File Khởi Chạy

Các file chính:

- `docker-compose.yml`: full stack CPU-safe, dùng cho máy mới.
- `docker-compose.gpu.yml`: override GPU cho `ai-service` và `pipeline`.
- `docker-compose.e2e.yml`: override cho backend e2e tests.
- `.env.app`: env local thật, không commit.
- `.env.app.example`: template cho `.env.app`.
- `.env.e2e.example`: template cho `.env.e2e`.
- `apps/*/.env.local.example`: template khi chạy từng service ngoài Docker.

Các file `.env`, `.env.*`, và `apps/*/.env*` là cấu hình local/private, trừ các file `*.example`.

## Repo Layout

- `apps/`: application services.
- `packages/contracts/`: schema/event contracts dùng chung.
- `packages/common/`: tiện ích dùng chung.
- `packages/clients/`: reusable clients.
- `infra/`: ghi chú/hạ tầng phụ trợ.
- `tests_shared/`: fixtures dùng chung cho test.
- `tools/`: mock tools và utilities.

## Ghi Chú Vận Hành

- Redis consumer groups được tạo tự động bởi các service consumer khi khởi động.
- CPU là default vì không phụ thuộc NVIDIA driver/runtime.
- GPU mode chỉ nên dùng khi host đã chạy được `nvidia-smi` và Docker nhìn thấy GPU.
