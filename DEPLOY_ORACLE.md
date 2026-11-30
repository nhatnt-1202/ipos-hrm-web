# Deploy miễn phí lên Oracle Cloud (Always Free)

Hướng dẫn chạy IPA **miễn phí, 24/7** trên một máy ảo (VM) Always Free của Oracle Cloud,
bằng Docker Compose (web + Postgres).

> Kết quả: app chạy luôn-bật tại `http://<IP-công-khai>`, scheduler canh đúng giây mở ca.

---

## 0. Chuẩn bị
- Một tài khoản Oracle Cloud (cần **thẻ để xác minh**, không bị trừ tiền với tài nguyên Always Free).
- Khoá SSH (có sẵn `~/.ssh/id_ed25519.pub`, nếu chưa có: `ssh-keygen -t ed25519`).
- 2 khoá bí mật của app (tạo ở máy bạn):
  ```bash
  python3 -c "import secrets;print('APP_SECRET='+secrets.token_urlsafe(48))"
  python3 -c "from cryptography.fernet import Fernet;print('FERNET_KEY='+Fernet.generate_key().decode())"
  ```

---

## 1. Tạo tài khoản & VM Always Free
1. Đăng ký tại https://www.oracle.com/cloud/free/ → chọn **Home Region** gần VN (vd *Singapore* / *Seoul*).
2. Vào **Compute → Instances → Create instance**.
3. **Image & shape:**
   - Image: **Canonical Ubuntu 22.04** (hoặc 24.04).
   - Shape: bấm **Change shape** → chọn loại ghi **"Always Free-eligible"**:
     - **VM.Standard.A1.Flex** (ARM) — chọn **1 OCPU / 6 GB** (tốt nhất), hoặc
     - **VM.Standard.E2.1.Micro** (x86) nếu ARM hết chỗ.
4. **SSH keys:** chọn **Paste public keys** → dán nội dung `~/.ssh/id_ed25519.pub`.
5. Giữ mặc định phần mạng (tạo VCN mới) → **Create**. Chờ tới khi **RUNNING**, ghi lại **Public IP address**.

---

## 2. Mở cổng 80 (và 443 nếu dùng HTTPS)
Oracle chặn cổng ở **2 lớp** — phải mở cả hai.

**Lớp 1 — Security List (VCN):**
1. Instance → bấm tên **VCN** → **Security Lists** → **Default Security List**.
2. **Add Ingress Rules:**
   - Source CIDR: `0.0.0.0/0`, IP Protocol: **TCP**, Destination Port: **80**
   - (tuỳ chọn) thêm một rule nữa cho port **443**.

**Lớp 2 — Tường lửa trong VM** (làm ở bước 4 sau khi SSH vào).

---

## 3. SSH vào VM & cài Docker
```bash
ssh ubuntu@<PUBLIC_IP>

# cài Docker + plugin compose
sudo apt-get update
sudo apt-get install -y ca-certificates curl git
curl -fsSL https://get.docker.com | sudo sh
sudo usermod -aG docker ubuntu
# đăng xuất rồi SSH lại để nhóm docker có hiệu lực
exit
ssh ubuntu@<PUBLIC_IP>
docker version   # kiểm tra
```

---

## 4. Mở cổng trong VM (firewall của Ubuntu trên Oracle)
Ảnh Ubuntu của Oracle chặn sẵn bằng iptables:
```bash
sudo iptables -I INPUT 6 -m state --state NEW -p tcp --dport 80 -j ACCEPT
sudo netfilter-persistent save
# nếu dùng 443 thì mở thêm:
# sudo iptables -I INPUT 6 -m state --state NEW -p tcp --dport 443 -j ACCEPT
# sudo netfilter-persistent save
```

---

## 5. Lấy code & cấu hình
```bash
git clone https://github.com/nhatnt-1202/ipos-hrm-web.git
cd ipos-hrm-web

# tạo .env (điền 2 khoá đã tạo ở bước 0, và 1 mật khẩu DB mạnh)
cp .env.example .env
nano .env
```
`.env` tối thiểu:
```
DB_PASSWORD=<mat_khau_db_manh>
APP_SECRET=<APP_SECRET_da_tao>
FERNET_KEY=<FERNET_KEY_da_tao>
TZ=Asia/Ho_Chi_Minh
```

---

## 6. Chạy
```bash
docker compose up -d --build
docker compose ps          # cả web và db phải "healthy/running"
docker compose logs -f web # xem log (Ctrl+C để thoát)
```
Schema được **tự nạp** lần đầu (Postgres chạy `schema.sql`).

Mở trình duyệt: **http://<PUBLIC_IP>** → đăng nhập bằng tài khoản iPOS HRM.

---

## 7. (Khuyên dùng) HTTPS — vì có nhập mật khẩu
Có domain thì thêm **Caddy** (tự xin SSL Let's Encrypt). Tạo `docker-compose.override.yml`:
```yaml
services:
  web:
    ports: []            # không mở 80 trực tiếp nữa
  caddy:
    image: caddy:2
    restart: unless-stopped
    ports: ["80:80","443:443"]
    command: caddy reverse-proxy --from <ten-mien-cua-ban> --to web:8000
    depends_on: [web]
```
Trỏ A record của domain về `<PUBLIC_IP>`, mở thêm cổng 443 (bước 2 & 4), rồi:
```bash
docker compose up -d
```
> Không có domain: dùng **Cloudflare Tunnel** (miễn phí) cũng ra HTTPS mà không cần mở cổng.

---

## 8. Cập nhật code sau này
```bash
cd ~/ipos-hrm-web
git pull
docker compose up -d --build
```

## 9. Lưu ý
- **Chỉ 1 web service** (compose đã vậy) để scheduler không bắn trùng.
- VM Always Free: giữ instance hoạt động (app chạy liên tục là đủ) để tránh bị thu hồi khi *idle* kéo dài.
- Sao lưu DB khi cần: `docker compose exec db pg_dump -U ipos ipos > backup.sql`.
- Xem nhật ký đăng ký trong chính app (mục **Nhật ký hoạt động**).
