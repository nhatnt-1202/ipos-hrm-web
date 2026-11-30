#!/usr/bin/env bash
# Chạy thử web tool ở máy local: tự dựng Postgres (Docker), sinh key, nạp schema, chạy server.
set -e
cd "$(dirname "$0")"

PG_NAME=ipos_local_pg
PG_PORT=55432
DB_URL="postgresql://postgres:test@127.0.0.1:${PG_PORT}/ipos"

# 1) venv + deps
if [ ! -d venv ]; then
  python3 -m venv venv
  ./venv/bin/pip -q install -r requirements.txt
fi

# 2) Postgres bằng Docker
if ! docker ps --format '{{.Names}}' | grep -q "^${PG_NAME}$"; then
  if docker ps -a --format '{{.Names}}' | grep -q "^${PG_NAME}$"; then
    docker start ${PG_NAME} >/dev/null
  else
    echo "Tạo Postgres..."
    docker run -d --name ${PG_NAME} -e POSTGRES_PASSWORD=test -e POSTGRES_DB=ipos \
      -p ${PG_PORT}:5432 postgres:16 >/dev/null
  fi
  for i in $(seq 1 40); do docker exec ${PG_NAME} pg_isready -U postgres >/dev/null 2>&1 && break; sleep 1; done
fi

# 3) .env (sinh key nếu chưa có)
if [ ! -f .env ]; then
  echo "Sinh .env..."
  APP_SECRET=$(./venv/bin/python -c "import secrets;print(secrets.token_urlsafe(48))")
  FERNET_KEY=$(./venv/bin/python -c "from cryptography.fernet import Fernet;print(Fernet.generate_key().decode())")
  cat > .env <<EOF
DATABASE_URL=${DB_URL}
APP_SECRET=${APP_SECRET}
FERNET_KEY=${FERNET_KEY}
TZ=Asia/Ho_Chi_Minh
PORT=8099
EOF
fi

# 3b) .env có thể là bản cũ (vd kiểu docker compose, thiếu biến): bổ sung khoá còn thiếu, KHÔNG đổi giá trị đã có
grep -q '^APP_SECRET=' .env || echo "APP_SECRET=$(./venv/bin/python -c "import secrets;print(secrets.token_urlsafe(48))")" >> .env
grep -q '^FERNET_KEY=' .env || echo "FERNET_KEY=$(./venv/bin/python -c "from cryptography.fernet import Fernet;print(Fernet.generate_key().decode())")" >> .env
# Chạy local luôn dùng Postgres của script này (biến môi trường thắng .env nên không phụ thuộc nội dung .env)
export DATABASE_URL="${DB_URL}" PORT=8099

# 4) Nạp schema (an toàn khi chạy lại nhờ IF NOT EXISTS)
docker exec -i ${PG_NAME} psql -U postgres -d ipos < schema.sql >/dev/null
echo "Schema OK."

# 5) Chạy server
echo "Mở trình duyệt: http://127.0.0.1:8099"
exec ./venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8099 --reload
