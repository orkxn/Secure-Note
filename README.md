# Ders Notu Dağıtım Sistemi

Ders notlarını yalnızca onaylı kullanıcılara sunan, her indirmede dosyaya kişiye özel iz ekleyen
web uygulaması. Mimari ve kurallar: [MIMARI.md](MIMARI.md).

Amaç **caydırmak ve iz sürebilmektir**. Sızmayı teknik olarak tamamen engellemez (bkz.
[Sınırlar](#sınırlar)).

İçindekiler: [Kurulum](#kurulum-docker) · [Kullanım](#kullanım) · [Ayarlar](#ayarlar) ·
[Deploy](#deploy) · [Yedekleme](#yedekleme-ve-geri-yükleme) · [Güncelleme](#güncelleme) ·
[Geliştirme](#yerel-geliştirme) · [Güvenlik](#güvenlik) · [Yayın öncesi](#yayın-öncesi-kontrol-listesi)

## Kurulum (Docker)

Gerekenler: Docker ve Docker Compose. LibreOffice imajın içinde kuruludur.

1. `.env.example` dosyasını `.env` adıyla kopyalayın.
2. `SECRET_KEY` için rastgele bir değer üretip `.env` içine yazın:
   ```bash
   python -c "import secrets; print(secrets.token_urlsafe(48))"
   ```
3. Başlatın ve ilk yöneticiyi oluşturun:
   ```bash
   docker compose up --build -d
   docker compose exec web python -m app.cli create-admin --email admin@example.com --name "Ad Soyad"
   ```
4. Tarayıcı: http://127.0.0.1:8000

Veritabanı ve yüklenen dosyalar `storage` adlı Docker volume'unda tutulur. Migration'lar her
başlangıçta otomatik uygulanır.

| İşlem | Komut |
|---|---|
| Günlükleri izle | `docker compose logs -f web` |
| Durdur (veriler kalır) | `docker compose down` |
| **Tüm verileri sil** | `docker compose down -v` |

## Kullanım

1. Öğrenciler `/register` sayfasından kayıt olur (durum: onay bekliyor).
2. Yönetici `/admin/users` sayfasından onaylar veya engeller. Engelleme, açık oturumları da kapatır.
3. Yönetici `/admin/documents` sayfasından PDF, Word veya PowerPoint yükler; dokümanı pasife alabilir.
   Dokümanlar silinmez, çünkü indirme kayıtları iz olarak saklanır.
4. Öğrenciler ana sayfadan arama yapıp kişiye özel PDF indirir (kullanıcı başına saatte 30).
5. `/admin/downloads`: indirme kayıtları ve toplu indirme uyarıları (son 7 günde saatlik sınıra
   ulaşanlar).
6. `/account`: e-posta ve parola değiştirme. Ad soyad ve öğrenci no filigrana yazıldığı için
   kullanıcı tarafından değiştirilemez.

### Saklama süresi

İndirme kayıtları `RETENTION_DAYS` (60) gün sonra **kalıcı olarak** silinir; süresi dolan oturumlar
da temizlenir. Silme, uygulama açılırken ve sonra saatte bir otomatik çalışır. Elle çalıştırmak
için: `docker compose exec web python -m app.cli purge`. Kullanıcı hesapları ve dokümanlar silinmez.

Silinen kayda ait bir dosya sonradan sızarsa koddan kişiye ulaşılamaz (dosyadaki görünür ad ve
numara yine okunabilir). Bir soruşturma sürüyorsa süre dolmadan bilgileri ayrıca kaydedin.

Uygulama, IP adresleri süresiz birikmesin diye erişim günlüğü tutmaz. Ters vekil sunucunun (nginx)
günlüklerinde IP bulunur; onları da en fazla 60 gün saklayacak şekilde `logrotate` ayarlayın.

### Sızıntı soruşturması

`/admin/investigate` sayfasında indirme kodunu elle girin veya sızan PDF'i yükleyin.

- Üst veri silinmiş, sayfa ayrılmış veya kenarlar kırpılmış olsa da gizli metinden kod aranır.
- Görüntüye çevrilmiş (taranmış, ekran görüntüsü) dosyalardan kod otomatik okunamaz; görünür
  filigranı gözle okuyup kodu elle girin.
- Sonuç, dosyanın **hangi hesapla** indirildiğini gösterir; kimin yaydığını tek başına kanıtlamaz.

## Ayarlar

`.env` dosyasından veya ortam değişkenlerinden okunur. Değişiklikten sonra `docker compose up -d`.

| Değişken | Varsayılan | Açıklama |
|---|---|---|
| `SECRET_KEY` | (zorunlu) | En az 32 karakter, rastgele. Değişirse herkesin oturumu kapanır. |
| `DEBUG` | `false` | Yalnızca geliştirmede `true` (`/docs` açılır). |
| `DATABASE_URL` | `sqlite:///storage/app.db` | Docker'da compose dosyası belirler. |
| `STORAGE_DIR` | `storage` | Yüklenen dosyalar. Docker'da compose dosyası belirler. |
| `MAX_UPLOAD_MB` | `50` | En büyük yükleme. |
| `SOFFICE_PATH` | boş | LibreOffice yolu; boşsa otomatik bulunur. |
| `CONVERSION_TIMEOUT_SECONDS` | `60` | Dönüştürme zaman aşımı. |
| `SESSION_IDLE_MINUTES` | `480` | İşlem yapılmazsa oturumun kapanacağı süre. |
| `SESSION_MAX_DAYS` | `7` | Oturumun en uzun ömrü. |
| `COOKIE_SECURE` | `true` | Canlıda `true` kalmalı. |
| `FORWARDED_ALLOW_IPS` | `127.0.0.1` | Güvenilen ters vekil adresi (bkz. Deploy). |
| `CLIENT_IP_HEADER` | boş | Gerçek IP'yi taşıyan başlık. Cloudflare arkasında `CF-Connecting-IP`. |
| `KVKK_CONTROLLER_NAME` | yer tutucu | Aydınlatma metnindeki veri sorumlusu. |
| `KVKK_CONTACT_EMAIL` | yer tutucu | Aydınlatma metnindeki iletişim adresi. |
| `RETENTION_DAYS` | `60` | İndirme kayıtlarının saklanacağı gün sayısı. |
| `SOURCE_CODE_URL` | bu deponun adresi | Sayfa altındaki kaynak kodu bağlantısı (AGPL). |

## Deploy

Uygulama yalnızca `127.0.0.1:8000` adresini dinler. İnternete **HTTPS sağlayan bir ters vekil
sunucu** üzerinden açın. Portu doğrudan dışarıya açmayın.

Örnek nginx yapılandırması (sertifika yollarını kendinize göre değiştirin; sertifika için Let's
Encrypt kullanılabilir). Bu örnek bir sunucuda denenmemiştir, `nginx -t` ile kontrol edin:

```nginx
server {
    listen 80;
    server_name notlar.example.com;
    return 301 https://$host$request_uri;
}

server {
    listen 443 ssl;
    server_name notlar.example.com;
    ssl_certificate     /etc/letsencrypt/live/notlar.example.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/notlar.example.com/privkey.pem;

    client_max_body_size 51m;          # MAX_UPLOAD_MB + 1
    proxy_read_timeout 180s;           # Word/PowerPoint dönüştürme süresi

    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
        # Üzerine yazın, EKLEMEYİN ($proxy_add_x_forwarded_for kullanmayın):
        # aksi halde istemci kendi IP adresini sahte gösterebilir.
        proxy_set_header X-Forwarded-For $remote_addr;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
}
```

`.env` içine ekleyin:

```
FORWARDED_ALLOW_IPS=*
```

Docker'da istekler uygulamaya Docker ağının adresinden geldiği için bu gereklidir. `*` yalnızca
port `127.0.0.1`'e bağlı kaldığı ve vekil sunucu yukarıdaki gibi başlığın üzerine yazdığı sürece
güvenlidir. Ayarlanmazsa:

- indirme kayıtlarında gerçek IP yerine vekilin adresi görünür,
- tüm kullanıcılar aynı giriş/kayıt sınırını paylaşır,
- HSTS başlığı gönderilmez.

Kontrol: yayından sonra kendi bilgisayarınızdan bir dosya indirin ve `/admin/downloads`
sayfasında kendi genel IP adresinizin göründüğünü doğrulayın.

Uygulama **tek süreçle** çalışmalıdır (`--workers` eklemeyin): giriş ve kayıt sınırları bellekte
tutulur, SQLite de tek yazıcı için uygundur.

### Cloudflare Tunnel ile

nginx yerine Cloudflare Tunnel kullanıyorsanız tünelin servis adresi `http://localhost:8000` olur ve
`.env` içine şunlar eklenir:

```
FORWARDED_ALLOW_IPS=*
CLIENT_IP_HEADER=CF-Connecting-IP
```

- `CLIENT_IP_HEADER` **şarttır**. Cloudflare, `X-Forwarded-For` başlığında ziyaretçinin kendi
  yazdığı değeri korur; bu ayar olmadan IP sahte gösterilebilir ve IP sınırları aşılabilir.
- `FORWARDED_ALLOW_IPS=*` HTTPS bilgisinin (HSTS) alınması içindir.
- Her iki ayar yalnızca porta tünel dışından erişilemiyorsa güvenlidir: `docker-compose.yml` içindeki
  `127.0.0.1:8000` bağlamasını değiştirmeyin.
- Cloudflare panelinde ziyaretçi IP başlıklarını kaldıran kuralı (**Remove visitor IP headers**)
  açmayın. Başlık gelmezse IP `unknown` kaydedilir ve herkes aynı giriş sınırını paylaşır.
  Sunucudan doğrudan `localhost` ile erişimde `unknown` görünmesi normaldir.
- Cloudflare HTTPS'i sonlandırır, yani trafik (parolalar dahil) onun sunucularından açık olarak
  geçer. KVKK değerlendirmesine ekleyin.

Kontrol: ayardan sonra telefonunuzun mobil bağlantısıyla bir dosya indirin ve `/admin/downloads`
sayfasında o bağlantının genel IP adresinin göründüğünü doğrulayın.

## Yedekleme ve geri yükleme

Yedek; veritabanını ve yüklenen dosyaları içerir. İkisi birlikte alınmalıdır. `.env` dosyasını da
ayrıca saklayın.

> Yedekler kişisel veri (ad, e-posta, öğrenci no, IP, parola özetleri) içerir. Şifreli ve erişimi
> kısıtlı bir yerde, sunucudan ayrı bir kopya olarak saklayın. Otomatik silme yedeklere ulaşmaz:
> **60 günden eski yedekleri siz silin.** Eski bir yedeği geri yüklerseniz süresi geçmiş kayıtlar
> uygulama açılırken yeniden silinir.

### Yedek alma

Tutarlı bir kopya için uygulama kısa süre durdurulur. Hedef klasör her seferinde **yeni** olmalıdır
(var olan bir klasör verilirse dosyalar onun içinde bir alt klasöre kopyalanır).

```bash
docker compose stop web
docker compose cp web:/app/storage ./backups/2026-01-31
docker compose start web
```

Yedeğin içinde `app.db`, `originals/` ve `masters/` bulunduğunu kontrol edin.

### Geri yükleme

**Dikkat:** ikinci komut mevcut tüm verileri kalıcı olarak siler. Önce yedeği kontrol edin ve
gerekiyorsa mevcut durumun da yedeğini alın.

```bash
docker compose stop web
docker compose down -v
docker compose create web
docker compose cp ./backups/2026-01-31/. web:/app/storage
docker compose run --rm --no-deps --user root web chown -R appuser:appuser /app/storage
docker compose up -d
```

`chown` adımı atlanırsa uygulama veritabanına yazamaz. Yedeği yılda birkaç kez ayrı bir makinede
geri yükleyip deneyin.

## Güncelleme

```bash
# önce yedek alın
git pull
docker compose up --build -d
docker compose logs -f web
```

## Sorun giderme

| Belirti | Olası neden |
|---|---|
| Konteyner sürekli yeniden başlıyor | `SECRET_KEY` eksik, kısa veya `change-me`. `docker compose logs web` |
| Giriş yapılıyor ama hemen giriş sayfasına dönülüyor | Siteye HTTP ile erişiliyor; `Secure` çerez gönderilmiyor. HTTPS kullanın. (Safari, `localhost` üzerinde de reddedebilir; yalnızca geliştirmede `COOKIE_SECURE=false`.) |
| "Form doğrulanamadı" | Sayfa uzun süre açık kalmış; yenileyin. |
| Word/PowerPoint yüklenemiyor | Dosya bozuk veya parolalı, ya da süre aşıldı. Yerelde LibreOffice kurulu olmayabilir. |
| Yönetici parolası unutuldu | `create-admin` ile farklı e-postayla yeni yönetici oluşturup eskisini engelleyin. |
| `port is already allocated` | 8000 portunu başka bir program veya eski bir kurulum kullanıyor. |

## Yerel geliştirme

```bash
python -m venv .venv
.venv\Scripts\activate            # Linux/macOS: source .venv/bin/activate
pip install -r requirements-dev.txt

copy .env.example .env            # Linux/macOS: cp .env.example .env
# .env içindeki SECRET_KEY'i değiştirin

alembic upgrade head
python -m app.cli create-admin --email admin@example.com --name "Ad Soyad"
uvicorn app.main:app --reload
```

Testler: `pytest`. LibreOffice kurulu değilse dönüştürme testleri atlanır ve yalnızca PDF
yüklenebilir.

Filigranı web olmadan denemek (sonuç `storage/sample/filigranli.pdf`):

```bash
python -m app.cli watermark-sample
python -m app.cli watermark-sample --input ders.pdf --output sonuc.pdf --name "Ad Soyad" --student-no 123
```

Model değişikliği sonrası:

```bash
alembic revision --autogenerate -m "aciklama"
alembic upgrade head
```

## Güvenlik

- Parolalar argon2id ile özetlenir (10-128 karakter).
- Sunucu tarafı oturum; çerez imzalı, `HttpOnly`, `Secure`, `SameSite=Lax`.
- Tüm POST istekleri CSRF denetiminden geçer. İndirme bağlantıları başka sitelerden açılamaz
  (`Sec-Fetch-Site` / `Referer` denetimi).
- Sınırlar: IP + e-posta başına 15 dakikada 5 hatalı giriş; IP başına 15 dakikada 50 hatalı giriş ve
  saatte 30 kayıt; kullanıcı başına saatte 30 indirme.
- Yüklenen dosyalar web kökü dışında, rastgele adlarla tutulur; yalnızca yetki denetimli adresten
  indirilir.
- Başlıklar ([app/headers.py](app/headers.py)): `Content-Security-Policy` (varsayılan her şey
  kapalı), `X-Content-Type-Options`, `Referrer-Policy`, `X-Frame-Options`,
  `Cross-Origin-Opener-Policy`, `Cross-Origin-Resource-Policy`, `Permissions-Policy`, HTTPS'te
  `Strict-Transport-Security`; sayfalarda `Cache-Control: no-store`.

### Sınırlar

- Ekran görüntüsü, fotoğraf veya çıktıda yalnızca görünür filigran kalır.
- PDF araçlarını bilen biri izleri temizlemeye çalışabilir.
- Parola sıfırlama (e-posta ile) yoktur.
- E-posta adresleri doğrulanmaz; onay verirken kişiyi siz kontrol edin.
- Çok eski tarayıcılar ne `Sec-Fetch-Site` ne `Referer` gönderirse, başka siteden gelen indirme
  bağlantısı ayırt edilemez.
- Veritabanı olarak yalnızca SQLite denenmiştir.

## Yayın öncesi kontrol listesi

- [ ] **Lisans (AGPL):** `SOURCE_CODE_URL` adresi site kullanıcılarına **açık** olmalı ve çalışan
      sürümle aynı kodu göstermelidir. Depo private ise bağlantı kullanıcılar için çalışmaz.
- [ ] **KVKK:** [Aydınlatma metni](app/templates/kvkk.html) taslaktır; hukuki sebepleri ve hesap
      bilgilerinin saklama süresini bir uzmana kontrol ettirin. `KVKK_CONTROLLER_NAME` ve
      `KVKK_CONTACT_EMAIL` değerlerinin sunucudaki `.env` dosyasında dolu olduğunu doğrulayın.
- [ ] `.env`: yeni ve güçlü `SECRET_KEY`, `DEBUG=false`, `COOKIE_SECURE=true`.
- [ ] HTTPS ters vekil kuruldu, `FORWARDED_ALLOW_IPS` ayarlandı ve gerçek IP görünüyor.
- [ ] Deneme hesapları ve deneme dokümanları temizlendi (temiz bir volume ile başlamak en kolayı).
- [ ] Yedekleme planlandı ve geri yükleme bir kez denendi.
- [ ] Docker ve Python bağımlılıkları için güvenlik güncellemeleri takip ediliyor.

## Lisans

Copyright (C) 2026 Orkun Keçeli

Bu program özgür yazılımdır; GNU Affero Genel Kamu Lisansı'nın 3. sürümü veya (tercihinize göre)
daha sonraki bir sürümü koşullarıyla dağıtabilir ve değiştirebilirsiniz. Program hiçbir garanti
verilmeden sunulur. Tam metin: [LICENSE](LICENSE).

PDF işleme için kullanılan [PyMuPDF](https://github.com/pymupdf/PyMuPDF) AGPL-3.0 lisanslıdır.
