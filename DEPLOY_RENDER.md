# Deploy miễn phí, KHÔNG cần thẻ: Render + Neon + cron ping

Stack hoàn toàn miễn phí, không cần thẻ tín dụng:
- **Neon** — PostgreSQL free (serverless).
- **Render** — web service free (deploy từ GitHub bằng Dockerfile).
- **cron-job.org** — ping `/healthz` để giữ app luôn thức (Render free ngủ sau 15' rảnh).

App **tự tạo bảng** khi khởi động nên không cần nạp schema tay.

---

## Phần A — Database Neon (Postgres free)

1. Vào https://neon.tech → **Sign up** (bằng GitHub, không cần thẻ).
2. **Create project** → đặt tên `ipos`, chọn region gần (Singapore nếu có).
3. Sau khi tạo, vào **Dashboard → Connection string** (hoặc **Connect**).
4. Copy chuỗi dạng:
   ```
   postgresql://<user>:<password>@<host>/<db>?sslmode=require
   ```
   Giữ lại để điền `DATABASE_URL` ở Phần B. (Chọn bản **pooled** nếu Neon có gợi ý.)

---

## Phần B — Web service trên Render

1. Vào https://render.com → **Sign up** bằng GitHub (không cần thẻ).
2. **New + → Web Service** → **Build and deploy from a Git repository** → chọn
   repo **`nhatnt-1202/ipos-hrm-web`**.
3. Cấu hình:
   - **Language/Runtime:** chọn **Docker** (Render tự nhận `Dockerfile`).
   - **Branch:** `main`
   - **Instance Type:** **Free**
   - **Region:** Singapore (gần VN) nếu có.
4. **Environment Variables** → Add:
   | Key | Value |
   |-----|-------|
   | `DATABASE_URL` | chuỗi Neon ở Phần A |
   | `APP_SECRET` | *(khoá bí mật của bạn)* |
   | `FERNET_KEY` | *(khoá bí mật của bạn)* |
   | `TZ` | `Asia/Ho_Chi_Minh` |
   > Không cần set `PORT` — Render tự cấp, app đã tự đọc.
5. (Tuỳ chọn) **Health Check Path:** `/healthz`.
6. Bấm **Create Web Service** → chờ build & deploy.
7. Xem **Logs** thấy `Schema OK` + `Scheduler đã khởi động` → mở URL
   `https://<tên>.onrender.com` → đăng nhập bằng tài khoản iPOS HRM.

---

## Phần C — Giữ app luôn thức (quan trọng!)

Render free **ngủ sau 15 phút** không có truy cập → scheduler sẽ không bắn. Dùng ping miễn phí:

1. Vào https://cron-job.org → đăng ký (miễn phí, không thẻ).
2. **Create cronjob:**
   - **URL:** `https://<tên>.onrender.com/healthz`
   - **Schedule:** mỗi **10 phút** (Every 10 minutes).
3. Lưu. Từ giờ app được ping liên tục → luôn thức → canh đúng giây mở ca.

> Mẹo: muốn chắc hơn vào đúng ngày mở ca (vd Thứ 5), tạo thêm 1 cronjob ping dày hơn
> (mỗi 2–3 phút) trong khung vài giờ trước giờ mở.

---

## Cập nhật code
Push lên GitHub → Render tự build lại (Auto-Deploy bật sẵn):
```bash
git add -A && git commit -m "..." && git push
```

## Lưu ý & giới hạn
- Render free có giới hạn ~750 giờ/tháng (đủ cho 1 service chạy liên tục) và có thể khởi động lại
  định kỳ — cron ping sẽ đánh thức lại ngay.
- Neon free có thể "ngủ" compute khi rảnh nhưng **tự thức khi có kết nối** (~1 giây) — không ảnh hưởng.
- Chỉ chạy **1 instance** web (mặc định) để scheduler không bắn trùng.
- Đây là phương án free/không-thẻ tốt nhất; nếu sau này có thẻ (kể cả **thẻ ảo** từ app ngân hàng
  như Cake/TPBank/Timo…), **Oracle Always Free VM** (`DEPLOY_ORACLE.md`) ổn định nhất cho kiểu
  giành ca từng giây.
