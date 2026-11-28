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

## Kullanım

1. `create-admin` ile ilk yöneticiyi oluşturun.
2. Öğrenciler `/register` sayfasından kayıt olur (durum: onay bekliyor).
3. Yönetici `/admin/users` sayfasından onaylar veya engeller.
4. Yönetici `/admin/documents` sayfasından PDF, Word veya PowerPoint yükler; dokümanı pasife alabilir.
5. Öğrenciler ana sayfadan arama yapıp kişiye özel PDF indirir (kullanıcı başına saatte 30 indirme).
6. Yönetici `/admin/downloads` sayfasında indirme kayıtlarını ve toplu indirme uyarılarını görür.
7. Herkes `/account` sayfasından e-posta ve parolasını değiştirebilir.
8. Dosya sızarsa yönetici `/admin/investigate` sayfasında kodu elle girer veya sızan PDF'i yükler.
   Görüntüye çevrilmiş (taranmış, ekran görüntüsü) dosyalardan kod otomatik okunamaz; görünür
   filigran gözle okunup kod elle girilmelidir.

Word/PowerPoint yüklemek için LibreOffice gerekir. Docker imajında kuruludur; yerelde kurulu değilse
yalnızca PDF yüklenebilir.

Yayına almadan önce `.env` içinde `KVKK_CONTROLLER_NAME` ve `KVKK_CONTACT_EMAIL` değerlerini
doldurun ve aydınlatma metnini ([app/templates/kvkk.html](app/templates/kvkk.html)) bir uzmana
kontrol ettirin.

Oturum çerezi `Secure` işaretlidir. `127.0.0.1` / `localhost` dışındaki bir adresten düz HTTP ile
deneme yapacaksanız (veya tarayıcınız çerezi kabul etmezse, ör. Safari) yalnızca geliştirme
ortamında `COOKIE_SECURE=false` yapın.

Giriş ve kayıt sınırlarının sayaçları bellekte tutulur: uygulama tek süreçle çalıştırılmalıdır.

IP başına sınırlar için uygulamanın gerçek istemci IP'sini görmesi gerekir. Ters vekil sunucu
(nginx vb.) arkasında `FORWARDED_ALLOW_IPS` ortam değişkenine vekil sunucunun adresini verin;
aksi halde tüm kullanıcılar tek IP gibi görünür ve aynı sınırı paylaşır.

## Filigranı deneme

```bash
python -m app.cli watermark-sample                      # örnek bir PDF üretip filigranlar
python -m app.cli watermark-sample --input ders.pdf --output sonuc.pdf --name "Ad Soyad" --student-no 123
```

Sonuç varsayılan olarak `storage/sample/filigranli.pdf` dosyasına yazılır. Bu yalnızca geliştirme
içindir: gerçek indirmeler diske kaydedilmez.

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
