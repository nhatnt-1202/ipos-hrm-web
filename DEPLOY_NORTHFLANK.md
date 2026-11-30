# Deploy miễn phí lên Northflank (không cần thẻ)

Hướng dẫn chạy IPA **miễn phí, luôn-bật, không cần thẻ tín dụng** trên Northflank (gói Sandbox).
App **tự tạo bảng** khi khởi động nên **không cần chạy `schema.sql` tay**.

> Kết quả: app có URL public HTTPS, scheduler chạy 24/7 canh đúng giây mở ca.
> ⚠️ Điều khoản gói free có thể thay đổi — xem https://northflank.com/pricing trước khi làm.

> ⚠️ **Cập nhật:** Northflank hiện **yêu cầu thêm thẻ** để xác minh (kể cả gói free). Nếu bạn không có thẻ, dùng `DEPLOY_RENDER.md` (Render + Neon + cron ping).

---

## 0. Chuẩn bị
- Code đã ở GitHub: `https://github.com/nhatnt-1202/ipos-hrm-web` ✅
- 2 khoá bí mật (tạo ở máy bạn):
  ```bash
  python3 -c "import secrets;print('APP_SECRET='+secrets.token_urlsafe(48))"
  python3 -c "from cryptography.fernet import Fernet;print('FERNET_KEY='+Fernet.generate_key().decode())"
  ```

---

## 1. Tạo tài khoản
1. Vào https://app.northflank.com/signup → **đăng ký bằng GitHub** (không cần thẻ).
2. Tạo một **Project** mới (chọn region gần, ví dụ Europe/US — tuỳ chọn có sẵn).

---

## 2. Tạo database PostgreSQL (addon)
1. Trong project → **Add new → Addon → PostgreSQL**.
2. Chọn gói **Free/Sandbox**, đặt tên (vd `ipos-db`) → **Create**.
3. Sau khi tạo xong, mở addon → tab **Connection Details**. Lấy **connection string** dạng:
   ```
   postgresql://<user>:<password>@<host>:<port>/<database>
   ```
   (Dùng bản **external** nếu có, hoặc internal nếu app cùng project.) Giữ lại để điền `DATABASE_URL`.

---

## 3. Tạo service web từ GitHub
1. Project → **Add new → Service → Deployment**.
2. **Source:** chọn **GitHub** → kết nối tài khoản → chọn repo **`ipos-hrm-web`**, nhánh `main`.
3. **Build:** chọn **Dockerfile** (Northflank tự nhận `Dockerfile` ở gốc repo).
4. **Port:** thêm cổng **8000**, bật **Public** (HTTP) → Northflank cấp một **URL công khai**.
5. **Instance/Resources:** chọn mức **Free/Sandbox** nhỏ nhất (đủ cho app này).

---

## 4. Biến môi trường
Trong service web → tab **Environment / Variables**, thêm:

| Biến | Giá trị |
|------|---------|
| `DATABASE_URL` | connection string từ bước 2 |
| `APP_SECRET` | khoá đã tạo ở bước 0 |
| `FERNET_KEY` | khoá đã tạo ở bước 0 |
| `TZ` | `Asia/Ho_Chi_Minh` |

> Không cần set `PORT` (app mặc định 8000, khớp cổng đã mở).

---

## 5. Deploy & kiểm tra
1. **Save/Deploy** → chờ Northflank build từ Dockerfile và chạy.
2. Xem **Logs** của service: thấy dòng `Schema OK (bảng đã sẵn sàng).` và `Scheduler đã khởi động.`
3. Mở **URL public** Northflank cấp → trang đăng nhập IPA → đăng nhập bằng tài khoản iPOS HRM.

App tự tạo 3 bảng (`accounts`, `configs`, `run_logs`) ngay lần chạy đầu.

---

## 6. Cập nhật code sau này
Chỉ cần push lên GitHub; Northflank tự build lại (nếu bật auto-deploy):
```bash
git add -A && git commit -m "..." && git push
```
Hoặc bấm **Redeploy** trong Northflank.

---

## 7. Lưu ý
- **Chỉ 1 instance** cho service web (scheduler chạy trong tiến trình — nhiều instance sẽ bắn trùng).
- Giữ `APP_SECRET` và `FERNET_KEY` cố định; đổi `FERNET_KEY` sẽ làm mật khẩu đã lưu không giải mã được.
- Nếu gói Sandbox của Northflank thay đổi/không còn free, có thể chuyển sang nền tảng khác mà
  **không sửa code** — chỉ cần một Postgres (`DATABASE_URL`) + chạy image từ `Dockerfile`.

---

## Phương án dự phòng (nếu Northflank không còn free)
- **Render** (không cần thẻ) — nhưng service free **ngủ sau 15 phút**. Có thể dùng một dịch vụ ping
  miễn phí (vd cron-job.org) gọi `/<url>/healthz` vài phút **trước giờ mở ca** để đánh thức app,
  rồi scheduler bắn. Kém chắc chắn cho kiểu giành ca từng giây, nhưng là lựa chọn free/không-thẻ.
- Khi có điều kiện (thẻ hoặc trả phí nhỏ): **Railway Hobby (~$5/thg)** hoặc **Oracle Always Free VM**
  là ổn định nhất — xem `DEPLOY_ORACLE.md`.
