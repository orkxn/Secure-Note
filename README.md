# Ders Notu Dağıtım Sistemi

Kişiye özel filigranlı ders notu dağıtımı. Mimari ve kurallar için: [MIMARI.md](MIMARI.md).

> Bu README Faz 6'da kurulum, yedekleme ve deploy notlarıyla genişletilecek.

## Yerel geliştirme

```bash
python -m venv .venv
.venv\Scripts\activate            # Linux/macOS: source .venv/bin/activate
pip install -r requirements-dev.txt

copy .env.example .env            # Linux/macOS: cp .env.example .env
# .env içindeki SECRET_KEY'i değiştir:
python -c "import secrets; print(secrets.token_urlsafe(48))"

alembic upgrade head
python -m app.cli create-admin --email admin@example.com --name "Ad Soyad"
uvicorn app.main:app --reload
```

Tarayıcı: http://127.0.0.1:8000

Testler: `pytest`

## Docker

```bash
docker compose up --build -d
docker compose exec web python -m app.cli create-admin --email admin@example.com --name "Ad Soyad"
docker compose logs -f web
```

Veritabanı ve yüklenen dosyalar `storage` adlı Docker volume'unda tutulur.

## Model değişikliği sonrası migration

```bash
alembic revision --autogenerate -m "aciklama"
alembic upgrade head
```
