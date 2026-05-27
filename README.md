# Face Recognition Attendance

`Face Recognition Attendance` là hệ thống điểm danh bằng nhận diện khuôn mặt được tổ chức theo mô hình monorepo. Dự án hướng tới một quy trình gần thời gian thực: nhận luồng camera, phát hiện khuôn mặt, nhận diện danh tính, ghi nhận sự kiện và hiển thị kết quả trên giao diện quản trị.

Hệ thống được chia thành nhiều service độc lập để tách rõ trách nhiệm kỹ thuật:

- `frontend`: giao diện quản trị và theo dõi realtime.
- `backend`: API nghiệp vụ, xác thực, quản lý dữ liệu chuẩn.
- `pipeline`: đọc camera, phát hiện khuôn mặt, tiền xử lý ảnh và phát sự kiện.
- `ai_service`: anti-spoofing, trích xuất embedding, tìm kiếm vector và trả kết quả nhận diện.

Ngoài ra, dự án còn sử dụng các dịch vụ hạ tầng đi kèm:

- `PostgreSQL`: lưu dữ liệu nghiệp vụ.
- `Redis`: event bus nội bộ qua Redis Streams.
- `MinIO`: lưu ảnh, snapshot và các object media.
- `Qdrant`: lưu vector embedding khuôn mặt.
- `MediaMTX`: phục vụ luồng RTSP/WebRTC cho camera demo.

## Mục tiêu của dự án

Hệ thống này phục vụ các nhu cầu chính:

- quản lý nhân sự và phòng ban
- đăng ký khuôn mặt cho từng nhân sự
- nhận diện người đã đăng ký từ luồng camera
- phát hiện người lạ hoặc dấu hiệu giả mạo
- ghi nhận sự kiện điểm danh và hiển thị trên dashboard
- hỗ trợ mô hình triển khai local bằng Docker để dễ demo và kiểm thử tích hợp

## Kiến trúc tổng quan

```mermaid
flowchart LR
    FE[Frontend] -->|REST + JWT| BE[Backend]
    FE -->|WebSocket business events| BE
    FE -->|WebSocket bbox overlay| PL[Pipeline]

    CAM[Camera / MediaMTX] --> PL

    BE --> PG[(PostgreSQL)]
    BE --> REDIS[(Redis Streams)]
    BE --> MINIO[(MinIO)]

    PL --> REDIS
    PL --> MINIO

    AI[AI Service] --> REDIS
    AI --> QD[(Qdrant)]
    AI --> MINIO
```

### Vai trò từng service

#### `frontend`

Frontend là lớp giao diện trực tiếp với người dùng, dùng để:

- đăng nhập và quản lý phiên làm việc
- gọi API tới backend
- nhận business events realtime từ backend
- nhận luồng bounding box realtime từ pipeline
- hiển thị dashboard, nhân sự, phòng ban, sự kiện và dữ liệu điểm danh

#### `backend`

Backend là trung tâm nghiệp vụ của hệ thống:

- cung cấp REST API cho frontend
- xác thực bằng JWT
- quản lý persons, departments, face registrations, recognition events
- consume event từ Redis Streams
- lưu dữ liệu chuẩn vào PostgreSQL
- phát sự kiện realtime sang frontend qua WebSocket

`backend` là nơi giữ `source of truth` cho dữ liệu nghiệp vụ.

#### `pipeline`

Pipeline chịu trách nhiệm xử lý luồng camera theo thời gian thực:

- đọc luồng camera từ RTSP hoặc MediaMTX
- motion detection
- face detection
- tracking
- quality filtering
- crop khuôn mặt
- phát event sang AI service
- phát bbox overlay cho frontend

Pipeline không ghi trực tiếp trạng thái nghiệp vụ vào PostgreSQL.

#### `ai_service`

AI service xử lý phần nhận diện:

- anti-spoofing
- trích xuất embedding bằng InsightFace
- tìm kiếm vector trên Qdrant
- quyết định người đã biết hoặc người lạ
- index vector khi đăng ký khuôn mặt

AI service tập trung vào inference và vector search, không giữ business state chính.

## Luồng xử lý chính

### 1. Luồng nhận diện realtime

1. `pipeline` đọc frame từ camera.
2. `pipeline` phát hiện khuôn mặt, tracking và lọc chất lượng.
3. `pipeline` gửi event `recognition.requested` sang Redis Stream `pipeline_ai`.
4. `ai_service` nhận event, chạy anti-spoofing, embedding và truy vấn Qdrant.
5. `ai_service` phát kết quả về stream `ai_backend`.
6. `backend` consume kết quả, lưu vào PostgreSQL và phát realtime sang `frontend`.
7. `frontend` hiển thị sự kiện nhận diện, người lạ hoặc cảnh báo giả mạo.

### 2. Luồng đăng ký khuôn mặt

1. `frontend` tạo yêu cầu đăng ký khuôn mặt cho một nhân sự.
2. `backend` lưu registration record và phát event sang stream `pipeline_backend`.
3. `pipeline` kiểm tra ảnh, crop face và chuẩn hóa dữ liệu đầu vào.
4. `pipeline` phát event sang `pipeline_ai`.
5. `ai_service` trích xuất embedding và upsert vào Qdrant.
6. `ai_service` gửi kết quả hoàn tất về `backend`.
7. `backend` cập nhật trạng thái đăng ký và trả kết quả ra giao diện.

## Cấu trúc thư mục

```text
.
├── apps/
│   ├── frontend/
│   ├── backend/
│   ├── ai_service/
│   └── pipeline/
├── packages/
│   ├── contracts/
│   ├── common/
│   └── clients/
├── docs/
├── infra/
├── tests_shared/
├── tools/
├── docker-compose.yml
├── docker-compose.ai.yml
├── docker-compose.e2e.yml
└── .env.app
```

### Ý nghĩa các thư mục chính

- `apps/`: mã nguồn của các service chính.
- `packages/contracts/`: schema contract dùng chung giữa backend, pipeline và AI service.
- `packages/common/`: code kỹ thuật dùng chung.
- `packages/clients/`: các client tái sử dụng cho HTTP, storage hoặc tích hợp nội bộ.
- `docs/`: tài liệu kiến trúc, API và các phần mô tả hệ thống.
- `infra/`: tài nguyên hạ tầng phục vụ môi trường local/dev.
- `tests_shared/`: fixtures, ảnh, video và dữ liệu dùng chung cho test.
- `tools/`: mock service hoặc script hỗ trợ phát triển độc lập.

## Tài liệu liên quan

Nếu cần hiểu sâu hơn, nên đọc thêm:

- [docs/system_architecture.md](/d:/Face%20Recognition/docs/system_architecture.md)
- [docs/system_api_and_contracts.md](/d:/Face%20Recognition/docs/system_api_and_contracts.md)
- [docs/backend_report_section.md](/d:/Face%20Recognition/docs/backend_report_section.md)
- [docs/frontend_report_section.md](/d:/Face%20Recognition/docs/frontend_report_section.md)

## Chạy dự án bằng Docker

Phần này mô tả cách chạy toàn bộ stack local bằng `docker compose`.

### Quick start

1. Sao chép file env mẫu:

```bash
cp .env.app.example .env.app
```

2. Khởi động toàn bộ stack (CPU-safe mặc định):

```bash
docker compose --env-file .env.app up --build -d
```

3. Dùng GPU (nếu host có NVIDIA và NVIDIA Container Toolkit):

```bash
docker compose --env-file .env.app -f docker-compose.yml -f docker-compose.gpu.yml up --build -d
```

Ghi chú ngắn: không cần sửa `.env.app` để “chọn chế độ” — chỉ chọn file compose phù hợp (thêm `-f docker-compose.gpu.yml` để bật cấu hình GPU).

Để dừng:

```bash
docker compose --env-file .env.app down
```

Để dừng và xóa dữ liệu volume local (mất dữ liệu):

```bash
docker compose --env-file .env.app down -v
```

### 1. Yêu cầu môi trường

Máy chạy cần có:

- Docker Desktop hoặc Docker Engine
- Docker Compose

Khuyến nghị:

- RAM đủ để chạy đồng thời PostgreSQL, Redis, MinIO, Qdrant, backend, frontend, pipeline và AI service
- nếu muốn dùng GPU, máy cần NVIDIA GPU và CUDA runtime tương thích với Docker

### 2. Cấu hình môi trường

Repo hiện đã có sẵn file `\.env.app` để chạy bằng Docker. File này chứa:

- mapping port từ container ra máy local
- thông số PostgreSQL, Redis, MinIO
- cấu hình bucket của MinIO
- tham số Qdrant
- biến cấu hình cho frontend và pipeline
- mapping port các dịch vụ ra máy host

Một số biến quan trọng:

- `FRONTEND_HOST_PORT=3000`
- `BACKEND_HOST_PORT=8000`
- `AI_SERVICE_HOST_PORT=8001`
- `PIPELINE_HOST_PORT=8002`
- `POSTGRES_HOST_PORT=5432`
- `REDIS_HOST_PORT=6379`
- `MINIO_API_HOST_PORT=9000`
- `MINIO_CONSOLE_HOST_PORT=9001`
- `QDRANT_HTTP_HOST_PORT=6333`

### 3. Khởi động hệ thống

Dùng các lệnh trong phần **Quick start** để khởi chạy. Khi chạy, hệ thống sẽ dựng và khởi động các service sau:

- **Hạ tầng**: `postgres`, `redis`, `minio`, `minio-init`, `qdrant`, `mediamtx`.
- **Migration**: `backend-migrate`.
- **Ứng dụng**: `backend`, `ai-service`, `pipeline`, `frontend`.

### 4. Khởi tạo Redis consumer groups

Thông thường, các consumer groups được các service tự động khởi tạo khi bắt đầu chạy. Nếu cần khởi tạo thủ công bằng tay (trong trường hợp lỗi), bạn có thể:

- Chạy file batch: `setup_redis_groups.bat`
- Hoặc chạy lệnh:
  ```bash
  docker compose exec redis redis-cli XGROUP CREATE ai_backend backend-consumers $ MKSTREAM
  docker compose exec redis redis-cli XGROUP CREATE pipeline_ai ai-consumers $ MKSTREAM
  ```
  *(Nếu báo lỗi `BUSYGROUP` thì có nghĩa là group đã tồn tại, có thể bỏ qua).*

### 5. Kiểm tra các service sau khi khởi động

Sau khi stack chạy xong, có thể kiểm tra các endpoint chính:

- Frontend: `http://localhost:3000`
- Backend API Docs: `http://localhost:8000/docs`
- Backend readiness: `http://localhost:8000/health/ready`
- AI Service: `http://localhost:8001`
- Pipeline: `http://localhost:8002`
- MinIO Console: `http://localhost:9001`
- Qdrant Dashboard: `http://localhost:6333/dashboard`

Ngoài ra, frontend mặc định được build để gọi:

- backend REST qua `http://localhost:8000`
- pipeline bbox WebSocket qua `ws://localhost:8002/ws/bbox`

### 7. Tài khoản mặc định

Trong `\.env.app`, backend seed sẵn tài khoản quản trị:

```env
AUTH_SEED_ADMIN_USERNAME=admin
AUTH_SEED_ADMIN_PASSWORD=admin123
```

Có thể dùng tài khoản này để đăng nhập vào frontend sau khi hệ thống khởi động.

### 8. Luồng camera mặc định

Mặc định `pipeline` dùng biến:

```env
CAMERA_SOURCES=rtsp://mediamtx:8554/mystream
```

Điều này có nghĩa là:

- nếu đang demo nội bộ, có thể phát luồng camera vào `MediaMTX`
- nếu có camera RTSP thật, có thể thay trực tiếp URL này trong `\.env.app`

### 9. Dừng hệ thống

Để dừng toàn bộ stack:

```bash
docker compose --env-file .env.app down
```

Để dừng và xóa luôn volume dữ liệu:

```bash
docker compose --env-file .env.app down -v
```

Chỉ dùng `down -v` khi chấp nhận mất dữ liệu local của PostgreSQL, Redis, MinIO và Qdrant.

## Các stream Redis đang dùng

Hệ thống hiện dùng các stream chính sau:

- `pipeline_backend`: backend gửi yêu cầu để pipeline xử lý đăng ký
- `pipeline_ai`: pipeline gửi yêu cầu nhận diện hoặc đăng ký sang AI
- `ai_backend`: AI service gửi kết quả nhận diện hoặc đăng ký về backend
- `pipeline.backend.events`: pipeline gửi các sự kiện validation hoặc overlay về backend

Đây là backbone giao tiếp bất đồng bộ giữa các service.

## Các cổng mặc định

| Thành phần | Cổng mặc định |
|---|---:|
| Frontend | `3000` |
| Backend | `8000` |
| AI Service | `8001` |
| Pipeline | `8002` |
| PostgreSQL | `5432` |
| Redis | `6379` |
| MinIO API | `9000` |
| MinIO Console | `9001` |
| Qdrant HTTP | `6333` |
| Qdrant gRPC | `6334` |
| MediaMTX RTSP | `8554` |
| MediaMTX RTMP | `1935` |
| MediaMTX HLS | `8888` |
| MediaMTX WebRTC | `8889` |

## Kiểm tra nhanh sau khi chạy

Sau khi `docker compose up` thành công, nên kiểm tra theo thứ tự:

1. Mở `http://localhost:3000` để xác nhận frontend lên bình thường.
2. Mở `http://localhost:8000/docs` để xác nhận backend sẵn sàng.
3. Mở `http://localhost:9001` để xác nhận MinIO hoạt động.
4. Mở `http://localhost:6333/dashboard` để xác nhận Qdrant hoạt động.
5. Kiểm tra log nếu một service không lên đúng:

```bash
docker compose logs backend --tail 200
docker compose logs ai-service --tail 200
docker compose logs pipeline --tail 200
docker compose logs frontend --tail 200
```

## Một số lưu ý khi phát triển

- `packages/contracts/` là nơi định nghĩa schema giao tiếp giữa các service. Nếu thay đổi event hoặc payload, nên cập nhật contract trước.
- `backend` là nơi giữ business state, không nên để `pipeline` hoặc `ai_service` tự ghi trực tiếp dữ liệu nghiệp vụ vào PostgreSQL.
- `Qdrant` chỉ phục vụ vector search, không thay PostgreSQL.
- `MinIO` là nơi lưu object binary như ảnh đăng ký, snapshot nhận diện và face crop.

## Hạn chế hiện tại

Ở trạng thái hiện tại, hệ thống vẫn có một số đặc điểm cần lưu ý:

- frontend đang dùng hai kênh realtime riêng: backend WebSocket và pipeline WebSocket
- pipeline chứa khá nhiều orchestration realtime trong một service
- auth guard có thể chưa phủ kín toàn bộ endpoint nghiệp vụ
- overlay realtime không phải là business source of truth, chỉ phục vụ quan sát trực quan

## Tóm tắt

Đây là hệ thống nhận diện khuôn mặt monorepo, được tối ưu để chạy nhanh bằng Docker:

1. Chuẩn bị file `.env.app` từ mẫu.
2. Chạy `docker compose` (mặc định CPU hoặc thêm file `.gpu.yml` nếu có GPU).
3. Mở frontend tại `http://localhost:3000` và bắt đầu trải nghiệm.
