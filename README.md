# IPA — Tự động đăng ký ca iPOS HRM

Web app giúp nhân viên **tự động đăng ký ca làm** trên hệ thống iPOS HRM theo lịch cố định,
không phải thức canh giờ mở đăng ký. Mỗi người đăng nhập bằng **chính tài khoản iPOS HRM**
của mình, chọn cửa hàng + các ca theo thứ, bật tự động. Server (luôn chạy) sẽ canh **đúng
giây mở đăng ký** rồi tự đăng nhập và đăng ký giúp, thử lại liên tục trong cửa sổ cấu hình —
phù hợp cả khi **giành ca từng giây**.

> Tech: **FastAPI + APScheduler + PostgreSQL**, giao diện server-render bằng **Jinja2 + Tailwind CSS**.

---

## Mục lục
1. [Tính năng](#1-tính-năng)
2. [Cách hoạt động](#2-cách-hoạt-động)
3. [Kiến trúc & cấu trúc code](#3-kiến-trúc--cấu-trúc-code)
4. [Yêu cầu](#4-yêu-cầu)
5. [Chạy thử ở máy (local)](#5-chạy-thử-ở-máy-local)
6. [Deploy lên Railway](#6-deploy-lên-railway-khuyên-dùng)
7. [Deploy cách khác (Render / VPS Docker)](#7-deploy-cách-khác)
8. [Biến môi trường](#8-biến-môi-trường)
9. [Cơ sở dữ liệu](#9-cơ-sở-dữ-liệu)
10. [Hướng dẫn sử dụng](#10-hướng-dẫn-sử-dụng)
11. [Tham chiếu API iPOS](#11-tham-chiếu-api-ipos-đã-kiểm-chứng)
12. [Bảo mật](#12-bảo-mật)
13. [Xử lý sự cố](#13-xử-lý-sự-cố)
14. [Giới hạn & lưu ý](#14-giới-hạn--lưu-ý)

---

## 1. Tính năng

- 🔐 **Đăng nhập bằng tài khoản iPOS HRM** — không cần tạo tài khoản riêng. App xác thực thẳng
  với server iPOS; đúng thì vào, sai thì báo lỗi.
- 👥 **Đa người dùng** — nhiều nhân viên cùng dùng, mỗi người có cấu hình lịch riêng.
- 🏪 **Chọn cửa hàng & ca theo thứ** — giao diện lưới: mỗi thứ (T2…CN) hiện các ca có thể đăng ký
  (Sáng/Chiều/Tối…), tick ca muốn đăng ký.
- 🗓️ **Đăng ký cho tuần hiện tại hoặc tuần kế tiếp.**
- ⏱️ **Canh giờ tới giây** — server tự đọc **giờ mở đăng ký từ iPOS** (không cần nhập tay),
  đăng nhập sẵn trước vài chục giây, rồi bắn đúng khoảnh khắc mở.
- 🔁 **Tự thử lại** trong một cửa sổ cấu hình (mặc định 120s, nhịp 400ms) tới khi đăng ký đủ ca.
- 🔔 **Nhật ký hoạt động** (trong tab Tài khoản) — xem từng lần chạy: ca nào OK, ca nào lỗi, lý do.
- ▶️ **Chạy thử ngay** — nút test không cần chờ tới giờ mở.
- 🌙 **Giao diện Tailwind** — sáng/tối tự động theo hệ điều hành, responsive mobile.
- 🔒 **Mật khẩu mã hoá** khi lưu (Fernet) — chỉ dùng để tự đăng nhập lại lúc đăng ký.

---

## 2. Cách hoạt động

```
Trình duyệt ──► FastAPI (web + API)
                   │
                   ├─ PostgreSQL
                   │     • accounts   : tài khoản iPOS (mật khẩu đã mã hoá) + employee_id/company_id
                   │     • configs    : cấu hình lịch của từng người (cửa hàng, ca, tuần, canh giờ)
                   │     • run_logs   : nhật ký mỗi lần chạy
                   │
                   └─ APScheduler (chạy trong cùng tiến trình web)
                         • planner (mỗi 3 giờ + lúc khởi động + khi user bật/lưu):
                             với mỗi cấu hình đang bật → đăng nhập iPOS, đọc giờ mở
                             (quy tắc tuần: open_register + time_open_register) → hẹn job "fire"
                             trước giờ mở `lead_seconds` giây.
                         • fire (đúng giờ):
                             1) đăng nhập sẵn (trước giờ mở `lead_seconds` giây)
                             2) mở sẵn kết nối TLS cho từng ca (3s trước khi gửi)
                             3) bắt đầu gửi từ 1s TRƯỚC giờ mở, MỖI CA MỘT LUỒNG (song song)
                             4) thử lại theo loại lỗi tới khi đủ ca hoặc hết `retry_window_seconds`
                             5) ghi nhật ký + lập lịch cho chu kỳ kế tiếp
```

### Chiến lược giành ca khi đông người (`grab` trong `app/scheduler.py`)

Đo trên iPOS thật (12/2026):

| Quan sát | Hệ quả cho chiến lược |
|---|---|
| iPOS có nhiều máy chủ, đồng hồ lệch nhau ~1s (header `Date` đi lùi liên tục) | Không thể canh đúng "giây mở" của iPOS. Tool **gửi dồn từ 1s trước giờ mở** (mỗi ca 200ms một lần, tới 3s sau giờ mở). Gửi sớm chỉ bị từ chối "Thời gian đăng kí…", không hại gì. |
| Khoá theo (nhân viên, ca, ngày): cùng một ca gửi song song thì bị "Đang xử lý…", **khác ca** gửi song song thì đều được nhận | **Mỗi ca một luồng, mỗi ca chỉ một request đang bay.** 3 ca song song mất ~130ms, tuần tự mất ~600ms. |
| Đăng ký lại ca đã có vẫn trả OK | Thử lại an toàn, không tạo bản ghi trùng. |
| Hết chỗ (hoặc ca không mở cho ngày đó): "Ca làm việc đã đủ số lượng đăng ký." | Vẫn thử lại theo nhịp thường tới hết cửa sổ, vì người khác có thể huỷ. Không gửi dồn. |
| Sai ca/cửa hàng: "Dữ liệu không hợp lệ…" | Dừng ca đó ngay, không thử lại vô ích. |
| Mất mạng / timeout | Thử lại, không làm chết cả lượt (trước đây một lỗi mạng làm dừng hết). |

Kết quả trên iPOS thật, 5 ca: tool cũ xong ca cuối sau **~1,24s**, tool mới nhận đủ 5 ca trong **144–357ms** sau giờ mở.
Khi một tool khác cũng bắn đúng giờ mở, **ca đầu tiên có thể hoà** (do nhịp 200ms và độ trễ mạng). Lợi thế nằm ở
các ca sau, nhờ gửi song song, và ở khả năng giành lại khi có người huỷ.
Các hằng số `BURST_*`, `MAX_WORKERS` ở đầu phần "giành ca" trong `app/scheduler.py`.

Kịch bản kiểm thử: `tests/test_contention.py` dựng iPOS giả có giờ mở, sức chứa, khoá theo ca, nhiều máy chủ
lệch đồng hồ và lỗi mạng. Bộ này gồm:
- giờ mở: gửi sớm, đồng hồ lệch, mở 0h Thứ 2;
- hết slot: hết từ đầu, có người huỷ trong/sau cửa sổ, còn một phần;
- lỗi: "Đang xử lý", lỗi mạng, sai ca, đăng ký lại;
- tranh chỗ: 2 hoặc 4 người cùng dùng tool, đối đầu tool cũ gửi tuần tự, đối đầu người bấm tay, quá nhiều ca.

**Giờ mở lấy từ đâu?** Không hard-code thứ hay giờ nào. App gọi
`GET /work-schedule-config/get?store_id=...` của iPOS và đọc **quy tắc lặp hằng tuần** của cửa hàng:
`type = WEEKLY`, `open_register` (thứ mở, `0=T2 … 6=CN`) và `time_open_register` (giờ mở `HH:MM`).
Từ đó tool **tự tính lần mở kế tiếp** (lần xuất hiện của quy tắc trong tuần này, hoặc tuần sau nếu đã qua)
và đặt job `fire` trước đó `lead_seconds` giây. Mỗi cửa hàng có thể có quy tắc riêng.

- Ví dụ "0h Thứ 5 hằng tuần" → `open_register=3`, `time=00:00` → tool bắn vào 00:00 mỗi Thứ 5.
- Công ty đổi thứ/giờ mở trên iPOS → tool tự theo ở lần đọc kế tiếp (planner đọc lại mỗi 3 giờ).
- Dự phòng: nếu iPOS không trả quy tắc tuần (loại khác `WEEKLY`), dùng `date_open_check` khi nó còn ở tương lai.
- **Tuần mục tiêu** (`this`/`next`) được tính **tại thời điểm mở**, không phải lúc job bắt đầu chờ.
  Ví dụ mở 0h Thứ 2: job chạy 23:58 Chủ nhật nhưng "tuần kế tiếp" tính từ Thứ 2.

---

## 3. Kiến trúc & cấu trúc code

```
ipos-hrm-web/
├─ app/
│  ├─ main.py          # FastAPI: routes, render trang, nút bật/tắt, chạy thử
│  ├─ ipos.py          # Client gọi API iPOS HRM (login, đọc cấu hình, đăng ký ca)
│  ├─ scheduler.py     # APScheduler: planner + fire (canh giờ tới giây)
│  ├─ db.py            # Truy cập PostgreSQL (psycopg) — accounts/configs/run_logs
│  ├─ auth.py          # Session cookie (JWT ký bằng APP_SECRET)
│  ├─ crypto.py        # Mã hoá/giải mã mật khẩu HRM (Fernet)
│  ├─ config.py        # Đọc biến môi trường
│  └─ templates/       # base.html, login.html, dashboard.html (Tailwind)
├─ schema.sql          # Tạo bảng PostgreSQL (chạy 1 lần)
├─ Dockerfile          # Image để deploy (Railway/Render/VPS)
├─ railway.json        # Cấu hình Railway (Dockerfile builder, 1 replica)
├─ Procfile            # Lệnh chạy (cho nền tảng dùng Procfile)
├─ requirements.txt    # Thư viện Python
├─ run_local.sh        # 1 lệnh chạy thử local (tự dựng Postgres + key + schema)
└─ .env.example        # Mẫu biến môi trường
```

**Các route chính:**

| Route | Method | Việc |
|-------|--------|------|
| `/` | GET | Chuyển hướng về `/login` hoặc `/dashboard` |
| `/login` | GET/POST | Trang & xử lý đăng nhập (xác thực qua iPOS) |
| `/logout` | POST | Đăng xuất |
| `/dashboard` | GET | Bảng điều khiển: cửa hàng, lưới ca, nhật ký |
| `/save-config` | POST | Lưu cấu hình lịch |
| `/toggle` | POST | Bật/tắt tự đăng ký |
| `/run-now` | POST | Chạy thử ngay (không chờ giờ mở) |
| `/api/logs` | GET | JSON nhật ký |
| `/healthz` | GET | Health check |

---

## 4. Yêu cầu

- **Python 3.11+** (khuyên 3.12) nếu chạy trực tiếp.
- **PostgreSQL 14+** (Railway Postgres, Supabase, hoặc Docker local).
- **Docker** (tuỳ chọn — để chạy local nhanh hoặc deploy bằng image).
- Tài khoản iPOS HRM hợp lệ để đăng nhập.

---

## 5. Chạy thử ở máy (local)

### Cách nhanh nhất (1 lệnh — cần Docker)
```bash
./run_local.sh
```
Script tự: tạo venv + cài thư viện → dựng Postgres bằng Docker → sinh `APP_SECRET`/`FERNET_KEY`
vào `.env` → nạp `schema.sql` → chạy server tại **http://127.0.0.1:8099**.

### Cách thủ công
```bash
python3 -m venv venv
./venv/bin/pip install -r requirements.txt

# 1 Postgres bất kỳ, ví dụ Docker:
docker run -d --name pg -e POSTGRES_PASSWORD=test -e POSTGRES_DB=ipos -p 55432:5432 postgres:16
docker exec -i pg psql -U postgres -d ipos < schema.sql

# tạo .env từ mẫu rồi điền
cp .env.example .env
#   DATABASE_URL=postgresql://postgres:test@127.0.0.1:55432/ipos
#   APP_SECRET=$(python -c "import secrets;print(secrets.token_urlsafe(48))")
#   FERNET_KEY=$(python -c "from cryptography.fernet import Fernet;print(Fernet.generate_key().decode())")

./venv/bin/uvicorn app.main:app --reload --port 8099
```
Mở http://127.0.0.1:8099 → đăng nhập bằng tài khoản iPOS HRM.

---

## 6. Deploy lên Railway (khuyên dùng)

Railway chạy app **luôn-bật** (hợp với scheduler canh giây) và có Postgres kèm.

1. **Đưa code lên GitHub** (repo này).
2. Railway → **New Project → Deploy from GitHub repo** → chọn repo. Railway tự nhận `Dockerfile`.
3. Trong project: **New → Database → PostgreSQL**. Railway tạo sẵn biến `DATABASE_URL`.
4. Vào **web service → Variables**, thêm:
   - `APP_SECRET` = chuỗi ngẫu nhiên (xem [mục 8](#8-biến-môi-trường))
   - `FERNET_KEY` = khoá Fernet
   - `TZ` = `Asia/Ho_Chi_Minh`
   - `DATABASE_URL` → bấm **Add Reference** trỏ tới Postgres vừa tạo.
5. **Nạp schema**: mở service Postgres → tab **Query** → dán nội dung `schema.sql` → Run.
   (hoặc từ máy: `psql "$DATABASE_URL" -f schema.sql`)
6. Deploy xong → mở **domain** Railway cấp → đăng nhập bằng tài khoản iPOS HRM.

> ⚠️ **Giữ đúng 1 instance** (không scale ngang). Scheduler chạy trong tiến trình; nhiều instance
> sẽ bắn trùng. `railway.json` đã đặt `numReplicas: 1`.

---

## 7. Deploy cách khác

### Render + Neon + cron ping — miễn phí, KHÔNG cần thẻ (xem `DEPLOY_RENDER.md`) ⭐
Web trên Render (free), Postgres trên Neon (free), cron-job.org ping `/healthz` để giữ app thức.
Hợp nhất khi không có thẻ tín dụng.

### Northflank (xem `DEPLOY_NORTHFLANK.md`)
Lưu ý: hiện **yêu cầu thêm thẻ** để xác minh tài khoản, nên không hợp nếu không có thẻ.

### Oracle Cloud — miễn phí, chạy VM (xem `DEPLOY_ORACLE.md`)
Always Free VM + Docker Compose. Ổn định 24/7 nhưng đăng ký cần thẻ để xác minh.

### Render
- **New → Web Service** (chọn Docker) từ repo.
- Thêm **Render PostgreSQL**, copy connection string vào `DATABASE_URL`.
- Set `APP_SECRET`, `FERNET_KEY`, `TZ`. Nạp `schema.sql`. Để 1 instance.

### VPS (Docker)
```bash
docker build -t ipa .
docker run -d --name ipa --restart unless-stopped \
  -e DATABASE_URL="postgresql://user:pass@host:5432/ipos" \
  -e APP_SECRET="..." -e FERNET_KEY="..." -e TZ="Asia/Ho_Chi_Minh" \
  -p 8000:8000 ipa
# nạp schema 1 lần: psql "$DATABASE_URL" -f schema.sql
```

### Dùng Supabase thay Postgres của nền tảng
Chỉ cần đặt `DATABASE_URL` trỏ tới Supabase (Project Settings → Database → Connection string),
rồi chạy `schema.sql` trong SQL Editor. Không cần sửa code.

---

## 8. Biến môi trường

| Biến | Bắt buộc | Ý nghĩa | Cách tạo |
|------|:---:|---------|----------|
| `DATABASE_URL` | ✅ | Chuỗi kết nối PostgreSQL | Railway/Render/Supabase cấp |
| `APP_SECRET` | ✅ | Khoá ký session cookie | `python -c "import secrets;print(secrets.token_urlsafe(48))"` |
| `FERNET_KEY` | ✅ | Khoá mã hoá mật khẩu HRM | `python -c "from cryptography.fernet import Fernet;print(Fernet.generate_key().decode())"` |
| `TZ` | nên có | Múi giờ (mặc định `Asia/Ho_Chi_Minh`) | — |
| `PORT` | tự động | Cổng chạy (nền tảng tự set) | — |

> Đổi `FERNET_KEY` sau khi đã có người lưu mật khẩu sẽ khiến **không giải mã được mật khẩu cũ**
> (họ cần đăng nhập lại). Giữ `FERNET_KEY` và `APP_SECRET` cố định & bí mật.

---

## 9. Cơ sở dữ liệu

> App **tự tạo bảng khi khởi động** (đọc `schema.sql`, dùng `IF NOT EXISTS`), nên thường
> **không cần chạy tay**. Chỉ cần `DATABASE_URL` trỏ tới một Postgres rỗng là đủ.
> (Muốn tạo thủ công vẫn được: `psql "$DATABASE_URL" -f schema.sql`.)

Mỗi lần khởi động app chạy lại `schema.sql` (viết để chạy lại an toàn) nên **DB đã có cũng tự được nâng cấp** khi
thêm cột mới (vd `configs.requires_approval`). `/readyz` báo chưa sẵn sàng nếu thiếu cột.

3 bảng:

- **`accounts`** — 1 dòng / tài khoản iPOS: `hrm_username`, `hrm_password_enc` (đã mã hoá),
  `employee_id`, `company_id`, `full_name`, `last_login_at`.
- **`configs`** — 1 dòng / tài khoản: `store_id`, `store_name`, `target_week` (`this`/`next`),
  `requires_approval` (quán cần quản lý duyệt ca, mặc định `true`),
  `items` (JSONB: `[{weekday, shift_id, shift_name}]`, weekday 0=T2…6=CN), `enabled`,
  `lead_seconds`, `retry_window_seconds`, `retry_interval_ms`.
- **`run_logs`** — nhật ký: `run_at`, `status` (`ok`/`error`/`info`), `message`, `target_date`, `shift_id`.

---

## 10. Hướng dẫn sử dụng

1. Mở web → **đăng nhập** bằng tài khoản iPOS HRM.
2. Vào tab **Đăng ký ca**: chọn **cửa hàng** (chỉ hiện nơi bạn đang làm việc), chọn **tuần**
   (hiện tại / kế tiếp), rồi tick các **ca theo thứ**. Mỗi ca hiện số chỗ còn lại.
   Các ca bạn chọn là **mẫu theo thứ** (T2, T3…), không gắn với một ngày cụ thể. Tuần được đăng ký thật sự ghi rõ ở
   tab Tổng quan, mục "Ca đã chọn trong tuần": khi **tự động chạy** là tuần tính từ ngày mở đăng ký, khi bấm
   **Đăng ký ngay** là tuần tính từ hôm nay (ví dụ hôm nay 30/11, iPOS mở Thứ 2 07/12, chọn "Tuần kế tiếp":
   đăng ký ngay → 07/12–13/12, tự động → 14/12–20/12).
3. Chọn một trong hai nút:
   - **Đăng ký tự động**: lưu lựa chọn và bật tự động. Hệ thống tự đăng ký đúng giờ mở đăng ký của iPOS
     (toast báo lần bắn kế tiếp). Khi đã bật, nút đổi thành **Cập nhật tự động**.
   - **Đăng ký ngay**: đăng ký các ca đang chọn lên iPOS ngay bây giờ (có hộp xác nhận), không cần bật tự động.
     Chỉ thử một lượt; iPOS chưa mở đăng ký hoặc từ chối thì báo ngay lý do.
4. (Tuỳ chọn) **Tuỳ chọn canh giờ**: đăng nhập trước bao nhiêu giây, thử lại trong bao lâu, nhịp thử lại.
5. Tắt tự động ở nút **Tắt tự động** trên tab Tổng quan.
6. Theo dõi chi tiết ở mục **Nhật ký hoạt động** trong tab **Tài khoản** (khi có lỗi gần đây, mục Tài khoản có chấm đỏ;
   bấm "Xem tất cả" ở Tổng quan sẽ mở thẳng tới mục này).

**Lịch làm việc (tab Lịch ca).** Xem các ca bạn đã đăng ký theo tuần, bố cục giống tab Đăng ký ca: nút ‹ › chuyển tuần,
dải chọn thứ, mỗi ngày một thẻ liệt kê ca kèm trạng thái. Mặc định mở tuần này (nếu có ca), không thì tuần có ca sớm nhất
từ hôm nay. Lịch được dựng từ các ca đã đăng ký; iPOS chưa trả "lịch chính thức" riêng cho tài khoản nên chưa dùng nguồn đó.

**Tính năng tuỳ chọn (Tài khoản → Tính năng), mặc định TẮT.** Để tập trung cho đăng ký tự động tuần kế tiếp:

| Công tắc | Tắt (mặc định) | Bật |
|----------|----------------|-----|
| **Đăng ký ngay** | ẩn nút "Đăng ký ngay"; server từ chối `/register-now`, `/run-now` | hiện nút, đăng ký các ca đang chọn ngay |
| **Đăng ký cho tuần hiện tại** | ẩn lựa chọn tuần, luôn đăng ký **tuần kế tiếp** (cấu hình cũ "tuần hiện tại" cũng tính là tuần kế tiếp) | hiện lựa chọn "Tuần hiện tại / Tuần kế tiếp" |

Bấm công tắc là lưu ngay. Tắt "tuần hiện tại" thì cấu hình tự về tuần kế tiếp và lịch tự động được đặt lại.

**Duyệt ca (Tài khoản → Duyệt ca).** Cài đặt theo nghiệp vụ của quán, điều khiển cách hiển thị ở Lịch ca, khối "Ca đã đăng ký"
và nhãn trên từng ca:

| Cài đặt | Ca vừa đăng ký | Ca được quản lý duyệt | Ý nghĩa |
|---------|----------------|------------------------|---------|
| **Cần duyệt** (mặc định) | Chờ duyệt | Đã duyệt | ca chỉ chắc chắn khi "Đã duyệt" |
| **Không cần duyệt** | Đã đăng ký | Đã đăng ký | đăng ký xong là có ca |

"Từ chối"/"Đã huỷ" luôn giữ nguyên ở cả hai chế độ. Cài đặt này chỉ đổi cách hiển thị, không đổi dữ liệu trên iPOS.

**Toast phản hồi.** Mọi thao tác đều báo kết quả thật, không phải chữ cố định: màu xanh là thành công,
vàng là làm được một phần, đỏ là thất bại kèm lý do (ví dụ chưa chọn ca, cửa hàng không thuộc nơi làm việc,
iPOS từ chối vì trùng giờ). "Đăng ký ngay" chạy nền nên toast hiện "Đang đăng ký…" rồi tự cập nhật khi có kết quả.
Bấm vào toast có nút "Xem" sẽ mở tab Tài khoản và cuộn tới mục Nhật ký.

**Dữ liệu luôn mới.** Mỗi lần đổi tab (hoặc bấm lại tab đang mở, hoặc quay lại trang) dashboard tự làm mới
dữ liệu mà không tải lại cả trang: trạng thái tự động, giờ bắn kế tiếp, nhật ký, cài đặt (đọc nhanh từ
`/dashboard?fast=1`, không gọi iPOS) và số chỗ, ca đã đăng ký, thông báo, hồ sơ từ iPOS (`/api/overview`).
Lựa chọn ca bạn đang chọn dở ở tab Đăng ký ca được giữ nguyên.

> Chỉ **nhân viên (STAFF)** mới đăng ký ca được; tài khoản chủ/quản lý (OWNER) iPOS không cho
> tự đăng ký. Công ty cũng phải **bật cho phép nhân viên đăng ký** (phía iPOS).

---

## 10b. Thông tin lấy từ iPOS hiển thị trên dashboard

Dashboard gọi `GET /api/overview` (đăng nhập mới dùng được, cache 20 giây, các API iPOS gọi song song nên
mất khoảng 0,5 giây). Chỉ **đọc** dữ liệu của chính người dùng:

| Khối | Hiển thị | Nguồn iPOS |
|------|----------|------------|
| Giờ mở đăng ký | Đếm ngược tới lúc mở (hoặc lúc đóng nếu đang mở), quy tắc mở hằng tuần, tuần được đăng ký | `work-schedule-config/get` |
| Số chỗ từng ca | "Còn 9/10 chỗ" (vàng khi ≤ 2, đỏ khi đầy), nhãn "Đã đăng ký · Chờ duyệt" trên ca của mình | `work-schedule-config/get-by-employee-v2` |
| Ca đã đăng ký | Danh sách + trạng thái (chờ duyệt, đã duyệt…) | `work-schedule-register/list` |
| Thông báo | **Tab Thông báo riêng**: danh sách thông báo từ iPOS (mới nhất trước, tối đa 50), không đếm chưa đọc | `notification/list` |
| Hồ sơ | Công ty, vai trò, loại hợp đồng, ngày vào làm | `account/me`, `company/info` |

Lưu ý:
- **Quyền riêng tư:** danh sách người cùng đăng ký một ca có tên/số điện thoại/ảnh của đồng nghiệp, app
  **chỉ đếm** và nhận ra ca của chính mình, không đưa các thông tin đó ra giao diện.
- Nếu cửa hàng không cho nhân viên xem số lượng (`is_view_number_employee_work_schedule`), app không hiện số chỗ.
- Trạng thái mới kiểm chứng được `PENDING`. iPOS chỉ cho duyệt từ đầu tuần được đăng ký, nên các
  trạng thái khác hiển thị theo đúng tên iPOS trả về.
- Chạy toàn bộ test (không cần mạng/DB): `python -m unittest discover -s tests -t . -v` hoặc từng nhóm
  `tests.test_routes`, `tests.test_fire`, `tests.test_contention`, `tests.test_flash`, `tests.test_formparse`, `tests.test_overview`, `tests.test_stores`.

## 11. Tham chiếu API iPOS (đã kiểm chứng)

Base URL: `https://hrmapi.ipos.vn/api/v2`

| Việc | Request |
|------|---------|
| Đăng nhập | `POST /account/login` — **form-urlencoded** `username`,`password` → `access_token` (Bearer JWT ~15 ngày, chứa `employee_id`, `company_id`) |
| Giờ mở đăng ký (cửa hàng) | `GET /work-schedule-config/get?store_id=...` → `type`, `open_register` (thứ), `time_open_register` (giờ), `date_open_check`, `date_close_check`, `is_register_work_schedule` |
| Ca có thể đăng ký (theo NV) | `GET /work-schedule-config/get-by-employee-v2?date_in=YYYY-MM-DD` → `results[].shift_data` |
| Danh sách cửa hàng | `GET /store/list` |
| Ca đã đăng ký | `GET /work-schedule-register/list` |
| **Đăng ký ca** | `POST /work-schedule-register/save` body `{ "shift_id", "date", "store_id" }` |

> ⚠️ Trường ngày khi **đăng ký** là **`date`** (KHÔNG phải `date_in`). Thiếu `store_id` sẽ bị
> chặn "Chi nhánh không cho phép". `dept_id`/`day` không bắt buộc (server tự điền).

Mã số thứ trong tuần của iPOS: `0=T2, 1=T3, 2=T4, 3=T5, 4=T6, 5=T7, 6=CN`.

---

## 12. Bảo mật

- Để tự đăng nhập lại lúc đăng ký (token iPOS chỉ sống ~15 ngày), server **phải lưu mật khẩu HRM**.
  Mật khẩu được **mã hoá bằng Fernet** (`FERNET_KEY`) trước khi ghi DB, không lưu dạng thô.
- Session người dùng là **JWT cookie** ký bằng `APP_SECRET`, `HttpOnly`, hạn 7 ngày.
- **Tự host**, không đưa cho bên thứ ba. Giữ bí mật `APP_SECRET`, `FERNET_KEY`, `DATABASE_URL`.
- `.env` đã nằm trong `.gitignore` — đừng commit secret.

---

## 13. Xử lý sự cố

| Hiện tượng | Nguyên nhân / cách xử lý |
|-----------|--------------------------|
| Đăng nhập báo sai tài khoản | Sai username/password iPOS, hoặc tài khoản chưa thuộc công ty nào. |
| "Chi nhánh không cho phép…" | Công ty chưa bật cho nhân viên đăng ký, hoặc thiếu `store_id`. |
| "Bạn không đủ điều kiện…" | Tài khoản là OWNER (không đăng ký được), hoặc chưa tới giờ mở / sai tuần. |
| Nhật ký báo 500 khi đăng ký | Kiểm tra body dùng trường `date` (không phải `date_in`); công ty test thiếu dữ liệu nền. |
| Không thấy "Lần bắn kế tiếp" | Chưa chọn cửa hàng, chưa bật, hoặc chưa có giờ mở từ server (planner chạy lại mỗi 3h). |
| Bắn trùng / đăng ký 2 lần | Đang chạy >1 instance → giảm về 1. |
| Kết nối DB lỗi | Sai `DATABASE_URL`, hoặc chưa chạy `schema.sql`. |

---

## 14. Giới hạn & lưu ý

- **Chạy 1 instance** để scheduler không bắn trùng.
- Quy tắc giờ mở đọc từ iPOS mỗi khi planner chạy (mỗi 3 giờ + lúc bật/lưu). Nếu công ty đổi thứ/giờ
  mở sát giờ mở, có thể lệch — khi đó dùng **Chạy thử ngay** hoặc đợi planner cập nhật.
- Chỉ hiểu quy tắc `type = WEEKLY`. Nếu iPOS dùng kiểu lặp khác, tool dùng `date_open_check` làm dự phòng.
- Tool chỉ thao tác trên **tài khoản của chính người dùng**; không chia sẻ token/mật khẩu.
- Hãy kiểm tra quy định công ty: nếu ca theo kiểu "ai nhanh người đó được", cân nhắc công bằng
  với đồng nghiệp.
