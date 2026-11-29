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
```

## 6. İndirme kodu

- Rastgele üret: `secrets` modülü ile, 10 karakter, karışabilecek harfler hariç alfabe (Crockford Base32: `0-9A-Z` minus `I L O U`).
- Biçim: `DL-XXXXX-XXXXX` (okuması ve düzenli ifadeyle aranması kolay).
- Çakışma olursa yeniden üret (unique constraint ile kontrol).

## 7. Filigran katmanları

Filigranlama tek bir modülde (`app/watermark.py`) olsun. Saf bir fonksiyon olsun: `watermark_pdf(master_pdf_bytes, user, download_code, timestamp) -> bytes`. Web katmanından bağımsız olarak test edilebilsin.

1. **Görünür çapraz filigran:** Her sayfanın ortasına, ~45 derece eğik, yarı saydam (%10–15 opaklık), gri renkte: `Ad Soyad · Öğrenci No · Tarih`. Büyük sayfalarda 2–3 kez tekrarla ki kırpılması zor olsun.
2. **Görünür alt bilgi:** Her sayfanın alt kenarında küçük puntoyla: `Bu dosya {ad soyad} için kişiye özel üretilmiştir. Paylaşılması yasaktır. {indirme kodu}`
3. **Gizli metin izi:** İndirme kodunu her sayfada birkaç farklı konuma çok küçük puntoyla (≈1pt), beyaz renkte yaz. Metin seçilip kopyalandığında ve PDF metni çıkarıldığında okunabilsin.
4. **Metadata izi:** Kodu PDF metadata'sına (`keywords`/`subject`) ve XMP metadata'ya yaz.

Not: Fiziksel çıktıya ve taramaya dayanıklı gelişmiş teknikler (harf/satır aralığı kodlama vb.) v1 kapsamında **değil**. Kodu ileride eklenebilecek şekilde düzenle.

## 8. Dönüştürme (Word/PowerPoint → PDF)

- Yükleme anında bir kez yapılır, sonuç `master_pdf_path`'e kaydedilir.
- LibreOffice'i subprocess ile, **zaman aşımı** ile (örn. 60 sn) ve geçici bir dizinde çalıştır. Her dönüşüm için ayrı bir `-env:UserInstallation` profil dizini kullan (eşzamanlı çalışmada kilitlenmeyi önler).
- Dönüşüm başarısız olursa dokümanı kaydetme, admin'e anlaşılır bir hata göster.
- Kabul edilen uzantılar: `.pdf .docx .doc .pptx .ppt`. Uzantıya ek olarak dosya içeriğinin (magic bytes) da kontrolünü yap. Maksimum boyut yapılandırmadan okunsun (varsayılan 50 MB).

## 9. Sayfalar ve endpoint'ler

**Genel**
- `GET/POST /register`: Kayıt formu. KVKK aydınlatma metni ve onay kutusu zorunlu. Kayıt sonrası durum `pending` olur.
- `GET/POST /login`, `POST /logout`
- `GET /kvkk`: Aydınlatma metni. Burada dosyaların kişiye özel işaretlendiği ve indirmelerin loglandığı **açıkça** yazmalı.

**Kullanıcı** (sadece `active` kullanıcılar)
- `GET /`: Doküman listesi (derse göre gruplu, arama)
- `GET /documents/{id}/download`: Kod üret → Download kaydı oluştur → filigranla → `Content-Disposition: attachment` ile stream et
- `GET/POST /account`: Profil ve parola değiştirme
- `GET/POST /upload`: Not yükle (admin de bunu kullanır). Not hemen yayınlanır.
- `GET /my-notes`: Kendi yüklediği notlar ve yayın durumları

**Admin**
- `GET /admin/users`: Kullanıcı listesi, onayla/engelle
- `GET /admin/documents`: Listele, pasife al / yayına al (yükleyen her zaman görünür)
- `GET /admin/downloads`: İndirme logları (kullanıcıya/dokümana göre filtre)
- `GET/POST /admin/investigate`: Sızıntı soruşturması:
  - (a) Kodu elle gir → kim, ne zaman, hangi dosya
  - (b) Sızan PDF'i yükle → metadata ve tüm sayfa metninden `DL-XXXXX-XXXXX` desenini düzenli ifadeyle ara → bulunan kod(lar)ı eşleştir ve sonucu göster. Kod bulunamazsa görünür filigrandaki adı aramak için çıkarılan metnin ilgili kısmını da göster.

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
- İndirme kayıtları 60 gün (yaklaşık 2 ay) saklanır, sonra otomatik silinir; süresi dolan oturumlar da silinir. Kullanıcı hesapları silinmez.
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
  converter.py       # LibreOffice dönüştürme
  codes.py           # indirme kodu üretimi ve regex
  investigate.py     # PDF'ten kod çıkarma
  routers/
    auth.py
    documents.py
    admin.py
  templates/
  static/
  cli.py
migrations/
storage/             # .gitignore'da; originals/ ve masters/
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
