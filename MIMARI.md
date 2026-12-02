# Proje: Ders Notu Dağıtım Sistemi (Kişiye Özel Filigranlı)

Sen bu projede benimle birlikte çalışan bir yazılım geliştiricisin. Aşağıda projenin amacı, mimarisi ve kuralları var. Bu dokümanı projenin referansı olarak kabul et. Dokümanla çelişen bir şey yapman gerekirse önce bana sor.

## 1. Amaç

Ders notlarını (PDF, Word, PowerPoint) yalnızca kayıtlı ve onaylı kullanıcıların indirebileceği bir web sitesi. Her indirilen dosyaya, indiren kişiye ve o indirmeye özel bir iz (filigran) eklenir. Dosya izinsiz yayılırsa, dosyadaki izden kimin indirdiği bulunabilir.

Gerçekçi hedef: **caydırmak ve iz sürebilmek.** Sızmayı teknik olarak %100 engellemek mümkün değil (örneğin ekranın telefonla çekilmesi). Bunu bir kusur olarak görüp aşırı karmaşık çözümlere girme.

## 2. Temel tasarım kararları (değiştirme)

- **Parolalar asla düz metin saklanmaz, asla dosyaya gömülmez.** Parolalar argon2id ile hash'lenir. Kimlik tespiti parolayla değil, her indirmede üretilen rastgele bir **indirme kodu** ile yapılır.
- **Her indirme için yeni bir kod üretilir.** Kod veritabanında `kod → kullanıcı, doküman, tarih, IP, user-agent` olarak saklanır. Böylece aynı kişinin farklı indirmeleri de ayırt edilebilir.
- **Kullanıcı listesini sadece admin görür.** Normal kullanıcılar başka kullanıcıları göremez.
- **Tüm dokümanlar PDF'e çevrilir.** Word/PowerPoint yüklendiğinde sunucuda bir kez PDF'e dönüştürülür ("master PDF"). Kullanıcıya her zaman filigranlı PDF verilir, orijinal .docx/.pptx asla verilmez.
- **Filigranlı dosya diske kaydedilmez.** Her indirmede master PDF'ten bellekte üretilir ve stream edilir.

## 3. Teknoloji yığını

- **Backend:** Python 3.12, FastAPI
- **Arayüz:** Sunucu tarafında render edilen Jinja2 şablonları + sade CSS (ayrı bir frontend framework'ü yok, React yok)
- **Veritabanı:** SQLite + SQLAlchemy 2.x (ileride PostgreSQL'e geçilebilecek şekilde yaz), migration için Alembic
- **PDF işleme:** PyMuPDF (`pymupdf`)
- **Dönüştürme:** LibreOffice headless (`soffice --headless --convert-to pdf`)
- **Parola hash:** `argon2-cffi`
- **Oturum:** İmzalı, HttpOnly, Secure, SameSite=Lax cookie ile sunucu tarafı session
- **Test:** pytest
- **Çalıştırma:** Docker + docker-compose (LibreOffice'in imaja kurulu olması için)
- **Yapılandırma:** `.env` dosyası + `pydantic-settings` (SECRET_KEY, veritabanı yolu, depolama yolu vb.)

## 4. Roller

- **Admin:** Doküman yükler/pasife alır, kullanıcı kayıtlarını onaylar/engeller, indirme loglarını görür, sızıntı soruşturması yapar.
- **Kullanıcı (öğrenci):** Giriş yapar, doküman listesini görür, doküman indirir ve yükler (bkz. Kullanıcı yüklemeleri). Yüklediği notların durumunu görür, kaldıramaz. Kendi bilgilerini ve parolasını değiştirebilir.

## 5. Veri modeli

```
User
  id, email (unique), full_name, student_no (nullable, unique),
  password_hash, role ("admin" | "user"),
  status ("pending" | "active" | "blocked"),
  kvkk_accepted_at, created_at, last_login_at

Document
  id, title, description, course (ders adı/kodu),
  original_filename, original_path, master_pdf_path,
  page_count, sha256, uploaded_by (User.id), created_at, is_active, show_uploader

Download
  id, code (unique, indeksli), user_id, document_id,
  created_at, ip_address, user_agent

CourseSubscription  (takip edilen ders)
  id, user_id, course_key, course (gösterilen yazım), created_at; (user_id, course_key) unique

Notification  (e-posta kuyruğu)
  id, user_id, document_id, created_at, sent_at, attempts; (user_id, document_id) unique
```

`User.email_verified_at`: adres bağlantıyla doğrulanınca dolar, adres değişince boşalır. Bildirim
yalnızca doğrulanmış adreslere gider.

## 6. İndirme kodu

- Rastgele üret: `secrets` modülü ile, 10 karakter, karışabilecek harfler hariç alfabe (Crockford Base32: `0-9A-Z` minus `I L O U`).
- Biçim: `DL-XXXXX-XXXXX` (okuması ve düzenli ifadeyle aranması kolay).
- Çakışma olursa yeniden üret (unique constraint ile kontrol).

## 7. Filigran katmanları

Filigranlama tek bir modülde (`app/watermark.py`) olsun. Saf bir fonksiyon olsun: `watermark_pdf(master_pdf_bytes, user, download_code, timestamp) -> bytes`. Web katmanından bağımsız olarak test edilebilsin.

1. **Görünür çapraz filigran:** Her sayfanın ortasına, ~45 derece eğik, yarı saydam (%10–15 opaklık), gri renkte: `Ad Soyad · Öğrenci No · Tarih · İndirme kodu`. Büyük sayfalarda 2–3 kez tekrarla ki kırpılması zor olsun. Kod burada da olduğu için bir fotoğraf bile kayda götürür.
2. **Görünür alt bilgi:** Her sayfanın alt kenarında küçük puntoyla: `Bu dosya {ad soyad} için kişiye özel üretilmiştir. Paylaşılması yasaktır. {indirme kodu}`
3. **Gizli metin izi:** İndirme kodunu her sayfada birkaç farklı konuma çok küçük puntoyla (≈1pt), beyaz renkte yaz. Metin seçilip kopyalandığında ve PDF metni çıkarıldığında okunabilsin.
4. **Metadata izi:** Kodu PDF metadata'sına (`keywords`/`subject`) ve XMP metadata'ya yaz.

Yerleşim: 1–3 her sayfa için **ayrı** bir bindirme (Form XObject) olarak eklenir; tek bir ortak nesne olsaydı onu boşaltmak tüm sayfaları temizlerdi. Gizli kodun iki kopyası daha sayfanın kendi içerik akışına yazılır ve akış tek parçaya birleştirilir; gizli kopyaların konumu her sayfada koddan türetilen küçük bir kaymayla değişir. Sayfalar ortak `/Resources` sözlüğü paylaşıyorsa önce her sayfaya kendi kopyası verilir (aksi halde süre sayfa sayısının karesiyle artar).

PDF işleri (filigran, yükleme işleme, soruşturma) `app/pdfjobs.py` ile ayrı süreçlerde çalışır: MuPDF thread-safe değil, tek süreçte tek kilit hepsini sıraya sokar. İndirmelerin kendi havuzu vardır; uzun bir soruşturma indirmeyi bekletmez.

Not: Fiziksel çıktıya ve taramaya dayanıklı gelişmiş teknikler (harf/satır aralığı kodlama vb.) v1 kapsamında **değil**. Kodu ileride eklenebilecek şekilde düzenle.

## 8. Dönüştürme (Word/PowerPoint → PDF)

- Yükleme anında bir kez yapılır, sonuç `master_pdf_path`'e kaydedilir.
- Docker'da LibreOffice ayrı `converter` konteynerinde çalışır (`app/converter_worker.py`): ağ yok, veritabanı ve `SECRET_KEY` yok; web uygulamasıyla yalnızca ortak bir kuyruk klasörü (`/spool`) paylaşır. `CONVERTER_SPOOL_DIR` boşsa dönüştürme web sürecinde yapılır (geliştirme).
- LibreOffice'i subprocess ile, **zaman aşımı** ile (örn. 60 sn) ve geçici bir dizinde çalıştır. Her dönüşüm için ayrı bir `-env:UserInstallation` profil dizini kullan (eşzamanlı çalışmada kilitlenmeyi önler).
- Dönüşüm başarısız olursa dokümanı kaydetme, admin'e anlaşılır bir hata göster.
- Kabul edilen uzantılar: `.pdf .docx .doc .pptx .ppt`. Uzantıya ek olarak dosya içeriğinin (magic bytes) da kontrolünü yap. Maksimum boyut yapılandırmadan okunsun (varsayılan 50 MB).

## 9. Sayfalar ve endpoint'ler

**Genel**
- `GET/POST /register`: Kayıt formu. KVKK aydınlatma metni ve onay kutusu zorunlu. Kayıt sonrası durum `pending` olur. E-posta ayarlıysa yanıttan sonra doğrulama bağlantısı gönderilir (zaten kayıtlı adres için gönderilmez); adres doğrulanmadan admin onaylayamaz (`needs_email_verification`). Parolası doğru ama adresi doğrulanmamış başvuran giriş yapmayı denerse bağlantı yeniden gönderilir (saatte 3). 7 günde doğrulanmayan başvurular saklama süresi işinde silinir.
- `GET/POST /login`, `POST /logout`
- `GET /kvkk`: Aydınlatma metni. Burada dosyaların kişiye özel işaretlendiği ve indirmelerin loglandığı **açıkça** yazmalı.

**Kullanıcı** (sadece `active` kullanıcılar)
- `GET /`: Doküman listesi (derse göre gruplu, arama, ders süzgeci, sayfalama). Ders kodları `app/courses.py` ile tek yazıma çevrilir (`ceng383` → `CENG 383`) ve koda göre gruplanır (`course_key`); arama, saklanan katlanmış metinde (`search_text`) SQL ile yapılır.
- `GET /documents/{id}/download`: Kod üret → Download kaydı oluştur → filigranla → `Content-Disposition: attachment` ile stream et
- `GET/POST /account`: Profil ve parola değiştirme, iki adımlı doğrulama (`/account/2fa`), hesabı kapatma (`/account/close`)
- `GET/POST /login/2fa`: Parolası doğru girilen ve 2FA'sı açık kullanıcıdan kod istenir
- `GET/POST /forgot-password`: "Şifremi unuttum". E-posta ayarlıysa aktif hesaba 1 saat geçerli sıfırlama bağlantısı gönderir; kayıtlı olmayan, onay bekleyen, engelli veya kapalı hesaplar için yanıt aynıdır. Hesap başına saatte 3, IP başına saatte 10 istek. Bağlantı `PUBLIC_BASE_URL` ile kurulur (Host başlığıyla değil), e-posta yanıttan sonra gönderilir.
- `GET/POST /reset/{token}`: Yöneticinin ürettiği (24 saat) veya e-postayla gelen (1 saat) tek kullanımlık bağlantıyla yeni parola
- `GET/POST /account/courses`: Ders takibi (not olan dersler + elle yazılan ders, en fazla 30). `POST /account/verify-email` doğrulama e-postası gönderir (saatte 3), `GET /verify-email/{token}` adresi doğrular (48 saat geçerli, adres değişince geçersiz).
- `GET/POST /unsubscribe/{token}`: E-postadaki bağlantı; tüm takipleri siler. POST, e-posta programlarının tek tık isteği (RFC 8058) için CSRF'ten muaftır; imzalı token yetkiyi kanıtlar.
- `GET/POST /upload`: Not yükle (admin de bunu kullanır). Not hemen yayınlanır.
- `GET /my-notes`: Kendi yüklediği notlar ve yayın durumları
- `GET/POST /documents/{id}/edit`: Not bilgilerini düzenleme (yükleyen veya admin; dosya değiştirilemez)
- `POST /documents/{id}/withdraw`, `/republish`: Yükleyen notunu kaldırır / yeniden yayınlar (admin kaldırdıysa yeniden yayınlayamaz)

**Admin**
- `GET /admin/users`: Kullanıcı listesi (arama, sayfalama), onayla/engelle, parola sıfırlama bağlantısı, 2FA kaldırma, hesap kapatma
- `GET /admin/audit`: Denetim kaydı (yönetici işlemleri, soruşturmalar, hesap güvenliği olayları)
- `GET /admin/documents`: Listele, pasife al / yayına al (yükleyen her zaman görünür)
- `GET /admin/downloads`: İndirme logları (kullanıcıya/dokümana göre filtre)
- `GET/POST /admin/investigate`: Sızıntı soruşturması:
  - (a) Kodu elle gir → kim, ne zaman, hangi dosya
  - (b) Sızan PDF'i, ekran görüntüsünü veya fotoğrafı yükle → metadata ve tüm sayfa metninden `DL-XXXXX-XXXXX` desenini düzenli ifadeyle ara → bulunan kod(lar)ı eşleştir ve sonucu göster. Metni olmayan sayfalar ve görseller OCR ile okunur (düz ve ±45° döndürülmüş, kontrastı artırılmış). OCR'ın okuduğu kod kayıtlarda yoksa en fazla 2 karakter farklı kayıtlı kodlar önerilir. Kod bulunamazsa filigran satırlarında adı veya öğrenci numarası geçen hesaplar önerilir ve çıkarılan metnin ilgili kısmı gösterilir.

### Ders bildirimleri

- Not yayınlanınca (yükleme, yeniden yayınlama, admin'in yayına alması, dersin değiştirilmesi) dersi takip eden, aktif ve adresi doğrulanmış kullanıcılar için `Notification` satırı eklenir; yükleyenin kendisi hariç. Her kullanıcı bir notu en fazla bir kez duyar.
- Web sürecindeki döngü dakikada bir çalışır: en eski bekleyen satırı `NOTIFY_DELAY_MINUTES`'tan eski olan her kullanıcıya bütün bekleyen notları tek e-postada gönderir. Gönderim anında not kaldırılmışsa, ders bırakılmışsa veya hesap pasifse satır silinir.
- E-posta SMTP relay ile gider (`app/mailer.py`); başarısız gönderim 5 kez denenir. Her e-postada `List-Unsubscribe` ve `List-Unsubscribe-Post` başlıkları vardır.
- `SMTP_HOST`, `MAIL_FROM` ve `PUBLIC_BASE_URL` dolu değilse kuyruğa hiçbir şey eklenmez.
- Günlük sınır (`MAIL_DAILY_LIMIT`, Türkiye saatine göre gün): sayaç `storage/mail-usage.json` dosyasında tutulur, yeniden başlatmada sıfırlanmaz. Bildirimler (`bulk=True`) sınırın %80'inde durur ve satırlar deneme sayılmadan ertesi güne kalır; parola sıfırlama ve adres doğrulama sınırın tamamını kullanabilir. Relay'in kabul etmediği mail sayılmaz.

### Kullanıcı yüklemeleri

- Onay beklemeden yayınlanır; admin sonradan pasife alabilir.
- Yükleyenin adı diğer kullanıcılara yalnızca yükleyen seçerse gösterilir (varsayılan: gizli).
- Öğrenciler yalnızca `.pdf .docx .pptx` yükleyebilir; 24 saatte en fazla 10 not; aynı dosya ikinci kez yüklenemez.
- Dışarıdan içerik yükleyen Word/PowerPoint dosyaları reddedilir; PDF'lerdeki betik, ek dosya ve otomatik eylemler temizlenir; indirme kodu içeren (daha önce indirilmiş) dosyalar kabul edilmez.

## 10. Güvenlik gereksinimleri

- Parolalar argon2id; minimum 10 karakter.
- Tüm POST formlarında CSRF koruması.
- Login denemelerinde rate limit (örn. IP + email başına 15 dakikada 5 hatalı deneme). Ayrıca IP başına geniş bir üst sınır (15 dakikada 50 hatalı giriş, saatte 30 kayıt başvurusu).
- İndirmede rate limit (örn. kullanıcı başına saatte 30 indirme). Toplu indirme girişimini admin panelinde işaretle.
- Yüklenen dosyalar web kök dizininin **dışında**, rastgele dosya adlarıyla saklanır. Dosyalara sadece yetki kontrolü yapan endpoint üzerinden erişilir. Statik dosya olarak asla servis edilmez.
- Path traversal'a karşı kullanıcıdan gelen dosya adı asla dosya yolu olarak kullanılmaz.
- Her endpoint'te rol ve `status == active` kontrolü (bunu dependency olarak yaz, her yerde tekrarlama).
- Hata mesajları iç bilgi sızdırmasın. Login hatası "e-posta veya parola hatalı" şeklinde genel olsun.
- İndirme kayıtları 60 gün (yaklaşık 2 ay) saklanır, sonra otomatik silinir; süresi dolan oturumlar da silinir. Denetim kayıtları 365 gün saklanır. Açık hesaplar silinmez; kapatılan hesabın giriş bilgileri hemen silinir, satırı ise ona bağlı indirme kaydı kalmayınca silinir.
- Yöneticiler için iki adımlı doğrulama (TOTP) zorunludur (`ADMIN_2FA_REQUIRED`).
- Yönetici işlemleri ve soruşturma sorguları denetim kaydına yazılır.
- İndirme bağlantıları başka sitelerden açılamaz.
- Proje AGPL-3.0 ile lisanslanır; arayüzde kaynak koduna bağlantı bulunur.
- Güvenlik başlıkları: `Content-Security-Policy`, `X-Content-Type-Options`, `Referrer-Policy`.
- İlk admin kullanıcısı bir CLI komutu ile oluşturulur (`python -m app.cli create-admin`). Hardcoded admin yok.

## 11. Klasör yapısı (öneri)

```
app/
  main.py            # FastAPI uygulaması, router kayıtları
  config.py          # pydantic-settings
  db.py              # engine, session
  models.py
  security.py        # hash, session, csrf, rate limit, yetki dependency'leri
  watermark.py       # saf filigran fonksiyonları
  converter.py       # LibreOffice dönüştürme (yerel veya kuyruk klasörü üzerinden)
  converter_worker.py # ayrı dönüştürücü konteynerin döngüsü
  codes.py           # indirme kodu üretimi ve regex
  courses.py         # ders adı normalleştirme ve gruplama anahtarı
  investigate.py     # PDF/görselden kod çıkarma, OCR
  pdfjobs.py         # PDF işleri için işçi süreç havuzları
  accounts.py        # parola sıfırlama, hesap kapatma
  audit.py           # denetim kaydı
  totp.py            # iki adımlı doğrulama kodları
  routers/
    auth.py
    account.py
    documents.py
    uploads.py
    admin.py
  templates/
  static/
  cli.py
migrations/
storage/             # .gitignore'da; originals/ ve masters/
scripts/             # update.sh, backup.sh
tests/
Dockerfile
docker-compose.yml
.env.example
README.md
```

## 12. Testler (zorunlu olanlar)

- `watermark_pdf` çıktısında: sayfa sayısı değişmemiş, kod metadata'da var, kod her sayfanın çıkarılan metninde var, ad soyad metinde var.
- **Uçtan uca iz testi:** Bir PDF'i filigranla → metadata'sını tamamen temizle → `investigate` modülü kodu hâlâ metinden bulabiliyor mu?
- İki farklı kullanıcı aynı dosyayı indirince farklı kodlar üretiliyor mu?
- Yetkisiz erişim: giriş yapmamış, `pending` ve `blocked` kullanıcılar indiremiyor. Normal kullanıcı admin sayfalarına erişemiyor.
- Dönüştürücü: örnek bir .docx ve .pptx başarıyla PDF'e dönüşüyor (LibreOffice yoksa test skip edilsin).

## 13. Geliştirme aşamaları

Projeyi aşağıdaki fazlarla geliştir. **Her fazın sonunda dur, ne yaptığını kısaca özetle, nasıl çalıştırıp deneyeceğimi söyle ve benden onay bekle.** Bir sonraki faza kendiliğinden geçme.

- **Faz 1:** Proje iskeleti, config, veritabanı modelleri, Alembic, `create-admin` CLI, Docker kurulumu. Uygulama ayağa kalkıp boş bir sayfa göstersin.
- **Faz 2:** Kayıt, giriş/çıkış, session, CSRF, rate limit, KVKK sayfası, admin kullanıcı onay ekranı.
- **Faz 3:** `watermark.py` + `codes.py` + testleri (web'den bağımsız). Bir komutla örnek bir PDF'i filigranlayıp sonucu görebileyim.
- **Faz 4:** Admin doküman yükleme + LibreOffice dönüştürme + doküman listesi + filigranlı indirme + indirme logları + profil ve parola değiştirme (`/account`).
- **Faz 5:** Sızıntı soruşturma sayfası + uçtan uca testler.
- **Faz 6:** Güvenlik başlıklarının gözden geçirilmesi, README (kurulum, yedekleme, deploy notları).

## 14. Çalışma kuralları

- Ben bu konuda öğreniyorum. Önemli kararları ve neden öyle yaptığını kısaca açıkla, ama uzun dersler verme.
- Gereksiz bağımlılık ekleme. Bir paket eklemeden önce neden gerektiğini söyle.
- Kod içi yorumlar ve değişken adları İngilizce, kullanıcı arayüzü metinleri Türkçe olsun.
- Bu dokümanda belirsiz kalan bir nokta çıkarsa tahmin yürütmek yerine bana sor.

Şimdi Faz 1'den başla.
